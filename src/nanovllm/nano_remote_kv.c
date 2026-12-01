#define _POSIX_C_SOURCE 200809L
#include "nano_remote_kv.h"
#include "nano_cache.h"
#ifdef NANO_WITH_CUDA
#include "nano_cuda.h"
#endif
#include "kvfabric/cache_service.h"
#include <errno.h>
#include <float.h>
#include <limits.h>
#include <openssl/evp.h>
#include <poll.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sys/eventfd.h>
#include <unistd.h>

_Static_assert(INT_MAX == INT32_MAX && CHAR_BIT == 8, "KV-Fabric token and byte width");

enum { NV_REMOTE_IO_BYTES = 64 * 1024 * 1024, NV_REMOTE_READS = 8 };

typedef struct NvSave {
    struct NvSave *next;
    kvf_hash hash;
    uint64_t deadline;
    unsigned char data[];
} NvSave;

typedef struct NvRemoteRequest {
    struct NvRemoteRequest *next, *queued_next;
    kvf_hash *keys;
    unsigned char *data;
    uint64_t deadline, lookup_ns, fetch_ns, ready_ns, queued_ns;
    uint64_t upload_queued_ns, upload_queue_ns, upload_ready_ns, upload_wait_ns;
    atomic_bool cancelled, done;
    kvf_status status;
    size_t bytes, pages, matched, batches;
    int reserved, upload_status;
    int blocks[];
} NvRemoteRequest;

typedef struct NvRemoteKV {
    kvf_cache_client *client;
    kvf_identity space;
    kvf_hash namespace, *hashes;
    kvf_uuid client_id;
    NvCache *cache;
    size_t page_half, page_bytes, window;
    unsigned write_limit, timeout_ms, save_prefix_tokens;
    kvf_transport transport;
    int completion, publish_generated, stopping;
    NvRemoteRequest *abandoned, *upload;
    NvRemoteStats stats;
    uint64_t *transfer_samples;
    size_t sample_capacity, sample_count;
    double prefill_ns_per_token, fetch_ns_per_byte;

    /* Readers and publishers own their buffers until the operation completes. */
    pthread_mutex_t lock;
    pthread_cond_t changed;
    pthread_t reader, publisher;
    NvRemoteRequest *read_head, *read_tail;
    NvSave *write_head, *write_tail;
    size_t readers, read_bytes, writers;
#ifdef NANO_WITH_CUDA
    pthread_cond_t upload_changed;
    pthread_t uploader;
    NvRemoteRequest *upload_work;
#endif
} NvRemoteKV;

static void notify(NvRemoteKV *r) {
    uint64_t one = 1;
    while (write(r->completion, &one, sizeof(one)) < 0 && errno == EINTR)
        continue;
}

static uint32_t remaining_ms(uint64_t deadline) {
    uint64_t now = kvf_now_ms();
    return deadline > now ? (uint32_t)(deadline - now) : 0;
}

void nv_remote_options_defaults(NvRemoteOptions *o) {
    *o = (NvRemoteOptions){.tenant = "default", .prefetch_timeout_ms = 1000,
                          .tp_size = 1, .pp_size = 1};
}

static int tokenizer_digest(const NvTokenizer *t, kvf_hash *out) {
    static const char domain[] = "Nano-VLLM tokenizer BPE v1";
    EVP_MD_CTX *md = EVP_MD_CTX_new();
    if (!md)
        return 0;
    uint32_t config[] = {(uint32_t)t->vocab_size, (uint32_t)t->max_length};
    int ok = EVP_DigestInit_ex(md, EVP_sha256(), NULL) == 1 &&
        EVP_DigestUpdate(md, domain, sizeof(domain) - 1) == 1 &&
        EVP_DigestUpdate(md, config, sizeof(config)) == 1;
    for (int i = 0; ok && i < t->vocab_size; ++i) {
        size_t bytes = strlen(t->vocab[i]);
        uint32_t length = (uint32_t)bytes;
        ok = bytes == length && EVP_DigestUpdate(md, &length, sizeof(length)) == 1 &&
            EVP_DigestUpdate(md, t->vocab[i], length) == 1 &&
            EVP_DigestUpdate(md, &t->scores[i], sizeof(t->scores[i])) == 1;
    }
    unsigned bytes;
    ok = ok && EVP_DigestFinal_ex(md, out->bytes, &bytes) == 1 && bytes == sizeof(out->bytes);
    EVP_MD_CTX_free(md);
    return ok;
}

static int make_identity(const NvEngine *e, const NvTokenizer *tokenizer, NvRemoteOptions o,
                         kvf_namespace *space) {
    const NvCache *cache = &e->cache;
    const NvConfig *model = &e->model->config;
    uint32_t endian = 1;
    if (*(const unsigned char *)&endian != 1 || sizeof(float) != 4 ||
        FLT_RADIX != 2 || FLT_MANT_DIG != 24 || FLT_MAX_EXP != 128)
        return -1;
    int head_dim = model->dim / model->n_heads;
    size_t layer = nv_cache_block_elements(cache) / (size_t)cache->layers;
    if (cache->layers != model->n_layers || cache->kv_dim != head_dim * model->n_kv_heads ||
        layer / (size_t)cache->block_size != (size_t)cache->kv_dim ||
        layer % (size_t)cache->block_size || (unsigned)cache->block_size > KVF_MAX_TOKENS_PER_PAGE ||
        (unsigned)cache->layers > KVF_MAX_LAYERS || layer > KVF_MAX_LAYER_BYTES / (2 * sizeof(float)))
        return -1;

    *space = (kvf_namespace){.tokens_per_page = (uint32_t)cache->block_size,
        .layers = (uint32_t)cache->layers, .bytes_per_layer = (uint32_t)(2 * layer * sizeof(float)),
        .dtype = KVF_F32, .tp_size = 1, .pp_size = 1};
    static const char layout[] = "Nano-VLLM KV v2: all layers K then all layers V; f32le; zero pad to 4096";
    uint8_t canonical[sizeof(layout) + 6 * sizeof(uint32_t)];
    kvf_writer writer = {.buffer = canonical, .capacity = sizeof(canonical)};
    kvf_put_bytes(&writer, layout, sizeof(layout));
    kvf_put_u32(&writer, (uint32_t)model->n_kv_heads);
    kvf_put_u32(&writer, (uint32_t)head_dim);
    kvf_put_u32(&writer, space->layers);
    kvf_put_u32(&writer, space->tokens_per_page);
    kvf_put_u32(&writer, space->dtype);
#ifdef NV_USE_OPENBLAS
    kvf_put_u32(&writer, cache->cuda ? 2 : 1);
#else
    kvf_put_u32(&writer, cache->cuda ? 2 : 0);
#endif
    kvf_hash digest;
    return !writer.failed &&
        kvf_hash_bytes(e->model->mapping, e->model->mapping_size, &space->model) == KVF_OK &&
        tokenizer_digest(tokenizer, &space->tokenizer) &&
        kvf_hash_bytes(canonical, writer.size, &space->layout) == KVF_OK &&
        kvf_hash_bytes(o.tenant, strlen(o.tenant), &space->tenant) == KVF_OK &&
        kvf_identity_hash(space, &digest) == KVF_OK;
}

static int snapshot_block(NvCache *cache, int block, void *host, size_t half) {
#ifdef NANO_WITH_CUDA
    if (cache->cuda)
        return nv_cuda_remote_snapshot(cache, block, host, half);
#endif
    nv_cache_copy_block(cache, block, host, half, 0);
    return 1;
}

#ifdef NANO_WITH_CUDA
static void *wait_upload(void *arg) {
    NvRemoteKV *r = arg;
    pthread_mutex_lock(&r->lock);
    for (;;) {
        while (!r->upload_work && !r->stopping)
            pthread_cond_wait(&r->upload_changed, &r->lock);
        NvRemoteRequest *request = r->upload_work;
        if (!request)
            break;
        r->upload_work = NULL;
        pthread_mutex_unlock(&r->lock);
        uint64_t start = kvf_now_ns();
        int ok = nv_cuda_remote_wait(r->cache);
        uint64_t done = kvf_now_ns();
        pthread_mutex_lock(&r->lock);
        request->upload_status = ok ? 1 : -1;
        request->upload_queue_ns = start - request->upload_queued_ns;
        request->upload_wait_ns = done - start;
        request->upload_ready_ns = done;
        pthread_cond_broadcast(&r->upload_changed);
        notify(r);
    }
    pthread_mutex_unlock(&r->lock);
    return NULL;
}
#endif

static kvf_status cache_call(NvRemoteKV *r, kvf_opcode op, const kvf_hash *keys, size_t count,
                              uint64_t deadline, void *data, size_t *matched) {
    uint32_t timeout = remaining_ms(deadline);
    return timeout ? kvf_cache_client_call(r->client, op, &r->client_id, &r->namespace,
        (uint32_t)r->page_bytes, keys, count, timeout, data, matched) : KVF_TIMEOUT;
}

static void *publish_pages(void *context) {
    NvRemoteKV *r = context;
    pthread_mutex_lock(&r->lock);
    for (;;) {
        while (!r->write_head && !r->stopping)
            pthread_cond_wait(&r->changed, &r->lock);
        NvSave *save = r->write_head;
        if (!save)
            break;
        r->write_head = save->next;
        if (!r->write_head)
            r->write_tail = NULL;
        pthread_mutex_unlock(&r->lock);
        kvf_status st = cache_call(r, KVF_CACHE_PUT, &save->hash, 1, save->deadline, save->data, NULL);
        free(save);
        pthread_mutex_lock(&r->lock);
        if (st == KVF_OK)
            ++r->stats.remote_published_pages;
        else
            ++r->stats.remote_publish_failures;
        --r->writers;
        pthread_cond_broadcast(&r->changed);
    }
    pthread_mutex_unlock(&r->lock);
    return NULL;
}

static kvf_status fetch_prefix(NvRemoteKV *r, NvRemoteRequest *request) {
    uint64_t start = kvf_now_ns();
    while (request->matched < request->pages) {
        if (atomic_load(&request->cancelled))
            return KVF_CANCELLED;
        size_t count = request->pages - request->matched;
        if (count > KVF_MAX_LOOKUP)
            count = KVF_MAX_LOOKUP;
        size_t found = 0;
        kvf_status st = cache_call(r, KVF_CACHE_LOOKUP, request->keys + request->matched, count,
                                   request->deadline, NULL, &found);
        if (st != KVF_OK)
            return st;
        request->matched += found;
        if (found < count)
            break;
    }
    request->lookup_ns = kvf_now_ns() - start;
    if (!request->matched)
        return KVF_OK;
    request->data = malloc(request->matched * r->page_bytes);
    if (!request->data)
        return KVF_LIMIT;
    start = kvf_now_ns();
    for (size_t i = 0; i < request->matched; i += r->window) {
        if (atomic_load(&request->cancelled))
            return KVF_CANCELLED;
        size_t count = request->matched - i;
        if (count > r->window)
            count = r->window;
        ++request->batches;
        kvf_status st = cache_call(r, KVF_CACHE_GET, request->keys + i, count, request->deadline,
                                   request->data + i * r->page_bytes, NULL);
        if (st != KVF_OK)
            return st;
    }
    request->fetch_ns = kvf_now_ns() - start;
    return KVF_OK;
}

static void *receive_pages(void *context) {
    NvRemoteKV *r = context;
    pthread_mutex_lock(&r->lock);
    for (;;) {
        while (!r->read_head && !r->stopping)
            pthread_cond_wait(&r->changed, &r->lock);
        NvRemoteRequest *request = r->read_head;
        if (!request)
            break;
        r->read_head = request->queued_next;
        if (!r->read_head)
            r->read_tail = NULL;
        pthread_mutex_unlock(&r->lock);
        request->queued_ns = kvf_now_ns() - request->queued_ns;
        request->status = fetch_prefix(r, request);
        request->ready_ns = kvf_now_ns();
        atomic_store(&request->done, 1);
        notify(r);
        pthread_mutex_lock(&r->lock);
    }
    pthread_mutex_unlock(&r->lock);
    return NULL;
}

static void destroy_remote(NvRemoteKV *r) {
    kvf_cache_client_destroy(r->client);
#ifdef NANO_WITH_CUDA
    if (r->cache->cuda)
        nv_cuda_remote_free(r->cache);
#endif
    if (r->completion >= 0)
        close(r->completion);
    free(r->transfer_samples);
    free(r->hashes);
    free(r);
}

int nv_engine_enable_remote(NvEngine *e, const NvTokenizer *tokenizer, NvRemoteOptions o) {
    if (!e || !e->model || !e->model->mapping || !e->model->mapping_size || !tokenizer ||
        !tokenizer->vocab || !tokenizer->scores || tokenizer->vocab_size != e->model->config.vocab_size ||
        !e->cache.enabled || e->remote || e->num_requests || !o.tenant || !*o.tenant ||
        o.tp_size != 1 || o.pp_size != 1 || !o.prefetch_timeout_ms || o.prefetch_timeout_ms > 30000 ||
        (unsigned)o.transport_mode > KVF_TRANSPORT_RDMA_RSOCKET ||
        (o.page_size && o.page_size != (unsigned)e->cache.block_size))
        return -1;
    kvf_identity space;
    int valid = make_identity(e, tokenizer, o, &space);
    if (valid != 1)
        return valid;

    size_t payload = (size_t)space.layers * space.bytes_per_layer;
    if (payload > KVF_CACHE_MAX_PAGE_BYTES)
        return -1;
    const char *endpoint = o.cache_endpoint ? o.cache_endpoint : "127.0.0.1:9100";
    NvRemoteKV *r = calloc(1, sizeof(*r));
    if (!r)
        return 0;
    r->completion = -1;
    r->space = space;
    r->cache = &e->cache;
    r->transport = o.transport_mode;
    r->timeout_ms = o.prefetch_timeout_ms;
    r->save_prefix_tokens = o.save_prefix_tokens;
    r->publish_generated = o.publish_generated;
    r->page_half = payload / 2;
    r->page_bytes = (payload + 4095) & ~(size_t)4095;
    r->window = (KVF_MAX_BATCH_BYTES - 60) / (r->page_bytes + sizeof(kvf_hash));
    if (r->window > KVF_MAX_BATCH_PAGES)
        r->window = KVF_MAX_BATCH_PAGES;
    r->write_limit = NV_REMOTE_IO_BYTES / r->page_bytes;
    if (!o.cache_capacity)
        o.cache_capacity = 32;
    if (r->write_limit > o.cache_capacity)
        r->write_limit = o.cache_capacity;
    r->hashes = calloc((size_t)e->cache.num_blocks, sizeof(*r->hashes));
    r->sample_capacity = o.transfer_sample_capacity;
    if (r->sample_capacity)
        r->transfer_samples = calloc(r->sample_capacity, sizeof(*r->transfer_samples));

    kvf_status status = kvf_cache_client_create_transport(endpoint,
        KVF_CACHE_REUSE_CONNECTION | KVF_CACHE_REUSE_BUFFERS, 2, r->transport, &r->client);
    if (status != KVF_OK) {
        destroy_remote(r);
        return status == KVF_INVALID ? -1 : 0;
    }
    r->completion = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
    if (r->completion < 0 || !r->hashes || (r->sample_capacity && !r->transfer_samples) ||
        kvf_identity_hash(&r->space, &r->namespace) != KVF_OK || kvf_uuid_new(&r->client_id) != KVF_OK ||
        pthread_mutex_init(&r->lock, NULL))
        goto failed;
    if (pthread_cond_init(&r->changed, NULL))
        goto mutex_ready;
#ifdef NANO_WITH_CUDA
    if (e->cache.cuda) {
        size_t initial = r->window < (size_t)e->cache.num_blocks ? r->window : (size_t)e->cache.num_blocks;
        if (!nv_cuda_remote_init(r->cache, payload, initial * payload) ||
            pthread_cond_init(&r->upload_changed, NULL))
            goto cond_ready;
        if (pthread_create(&r->uploader, NULL, wait_upload, r)) {
            pthread_cond_destroy(&r->upload_changed);
            goto cond_ready;
        }
    }
#endif
    if (pthread_create(&r->reader, NULL, receive_pages, r))
        goto upload_ready;
    if (pthread_create(&r->publisher, NULL, publish_pages, r)) {
        pthread_mutex_lock(&r->lock);
        r->stopping = 1;
        pthread_cond_broadcast(&r->changed);
        pthread_mutex_unlock(&r->lock);
        pthread_join(r->reader, NULL);
        goto upload_ready;
    }
    e->cache.remote = e->remote = r;
    return 1;

upload_ready:
#ifdef NANO_WITH_CUDA
    if (e->cache.cuda) {
        pthread_mutex_lock(&r->lock);
        r->stopping = 1;
        pthread_cond_signal(&r->upload_changed);
        pthread_mutex_unlock(&r->lock);
        pthread_join(r->uploader, NULL);
        pthread_cond_destroy(&r->upload_changed);
    }
cond_ready:
#endif
    pthread_cond_destroy(&r->changed);
mutex_ready:
    pthread_mutex_destroy(&r->lock);
failed:
    destroy_remote(r);
    return 0;
}

static kvf_status prefix_hash(NvRemoteKV *r, const NvSequence *s, int pages, kvf_hash *out) {
    *out = (kvf_hash){0};
    int start = pages;
    while (start > 0) {
        kvf_hash known = r->hashes[s->block_table[start - 1]];
        if (!kvf_hash_zero(known)) {
            *out = known;
            break;
        }
        --start;
    }
    int n = (int)r->space.tokens_per_page;
    for (int i = start; i < pages; ++i) {
        kvf_status st = kvf_page_hash(&r->space, *out, s->tokens + i * n, (uint32_t)n, out);
        if (st != KVF_OK)
            return st;
        r->hashes[s->block_table[i]] = *out;
    }
    return KVF_OK;
}

void nv_remote_publish(NvEngine *e, NvSequence *s) {
    NvRemoteKV *r = e->remote;
    if (r->save_prefix_tokens && (unsigned)s->computed > r->save_prefix_tokens)
        return;
    pthread_mutex_lock(&r->lock);
    int full = r->writers >= r->write_limit;
    pthread_mutex_unlock(&r->lock);
    if (full)
        return;

    int pages = s->computed / e->cache.block_size;
    NvSave *save = calloc(1, sizeof(*save) + r->page_bytes);
    if (!save)
        return;
    if (prefix_hash(r, s, pages, &save->hash) != KVF_OK ||
        !snapshot_block(&e->cache, s->block_table[pages - 1], save->data, r->page_half)) {
        free(save);
        return;
    }
    save->deadline = kvf_now_ms() + r->timeout_ms;
    pthread_mutex_lock(&r->lock);
    if (r->write_tail)
        r->write_tail->next = save;
    else
        r->write_head = save;
    r->write_tail = save;
    ++r->writers;
    pthread_cond_broadcast(&r->changed);
    pthread_mutex_unlock(&r->lock);
}

void nv_remote_evict(NvRemoteKV *r, int block) {
    r->hashes[block] = (kvf_hash){0};
}

int nv_remote_begin(NvEngine *e, NvSequence *s) {
    NvRemoteKV *r = e->remote;
    if (s->remote_checked)
        return 0;
    s->remote_checked = 1;

    /* Leave the final prompt position for the forward pass that produces logits. */
    int pages = (s->prompt_len - 1) / e->cache.block_size - s->num_blocks;
    if (pages <= 0)
        return 0;
    int room = e->cache.num_blocks - s->num_blocks - 1;
    if (pages > room)
        pages = room;
    pthread_mutex_lock(&r->lock);
    size_t budget = (NV_REMOTE_IO_BYTES - r->read_bytes) / r->page_bytes;
    unsigned readers = (unsigned)r->readers;
    pthread_mutex_unlock(&r->lock);
    if (pages <= 0 || !budget || readers >= NV_REMOTE_READS)
        return 0;
    if ((size_t)pages > budget)
        pages = (int)budget;
    if (r->fetch_ns_per_byte * r->page_bytes > r->prefill_ns_per_token * e->cache.block_size &&
        r->prefill_ns_per_token > 0) {
        ++r->stats.remote_admission_skips;
        return 0;
    }

    NvRemoteRequest *request = calloc(1, sizeof(*request) + (size_t)pages * sizeof(*request->blocks));
    if (!request)
        return 0;
    request->keys = malloc((size_t)pages * sizeof(*request->keys));
    kvf_hash parent;
    if (!request->keys || prefix_hash(r, s, s->num_blocks, &parent) != KVF_OK)
        goto failed;
    for (int i = 0; i < pages; ++i) {
        if (kvf_page_hash(&r->space, parent, s->tokens + s->computed + i * e->cache.block_size,
                          r->space.tokens_per_page, &request->keys[i]) != KVF_OK)
            goto failed;
        parent = request->keys[i];
    }
    atomic_init(&request->done, 0);
    atomic_init(&request->cancelled, 0);
    request->pages = (size_t)pages;
    request->bytes = (size_t)pages * r->page_bytes;
    request->deadline = kvf_now_ms() + r->timeout_ms;
    request->queued_ns = kvf_now_ns();
    s->remote_request = request;
    pthread_mutex_lock(&r->lock);
    if (r->read_tail)
        r->read_tail->queued_next = request;
    else
        r->read_head = request;
    r->read_tail = request;
    ++r->readers;
    r->read_bytes += request->bytes;
    pthread_cond_broadcast(&r->changed);
    pthread_mutex_unlock(&r->lock);
    ++r->stats.remote_prefetch_requests;
    return 1;
failed:
    free(request->keys);
    free(request);
    return 0;
}

#ifdef NANO_WITH_CUDA
static int compare_blocks(const void *a, const void *b) {
    int left = *(const int *)a, right = *(const int *)b;
    return (left > right) - (left < right);
}

#endif

static int reserve_pages(NvCache *cache, NvRemoteRequest *request, int pages) {
    int available = cache->free_count;
    /* SSD spill belongs to normal prefill. A remote reservation must finish
     * without waiting for a disk write or displacing a running request. */
    if (!cache->spill)
        for (int id = cache->oldest; id >= 0 && available < pages; id = cache->blocks[id].next)
            ++available;
    if (available < pages)
        return 0;

    while (request->reserved < pages) {
        if (kvf_now_ms() >= request->deadline)
            return 0;
        int block = nv_cache_allocate(cache);
        if (block < 0)
            return 0;
        request->blocks[request->reserved++] = block;
    }
#ifdef NANO_WITH_CUDA
    if (cache->cuda)
        qsort(request->blocks, (size_t)pages, sizeof(*request->blocks), compare_blocks);
#endif
    return 1;
}

static void discard_pages(NvRemoteKV *r, NvRemoteRequest *request) {
    while (request->reserved)
        nv_cache_discard_remote(r->cache, request->blocks[--request->reserved]);
}

static void free_request(NvRemoteKV *r, NvRemoteRequest *request) {
    pthread_mutex_lock(&r->lock);
    --r->readers;
    r->read_bytes -= request->bytes;
    pthread_mutex_unlock(&r->lock);
    free(request->keys);
    free(request->data);
    free(request);
}

static double ewma(double prior, double sample) {
    return prior > 0 ? prior + (sample - prior) / 8 : sample;
}

void nv_remote_note_forward(NvRemoteKV *r, uint64_t elapsed) {
    r->prefill_ns_per_token = ewma(r->prefill_ns_per_token, (double)elapsed);
}

int nv_remote_publish_generated(const NvRemoteKV *r) {
    return r->publish_generated;
}

static void finish_import(NvRemoteKV *r, NvSequence *s, NvRemoteRequest *request, int ready, int failed) {
    uint64_t start = kvf_now_ns();
    if (ready && !remaining_ms(request->deadline)) {
        ready = 0;
        failed = 1;
    }
    if (ready) {
        int pages = request->reserved;
        for (int i = 0; i < pages; ++i) {
            r->hashes[request->blocks[i]] = request->keys[i];
            nv_cache_commit_remote(r->cache, s, request->blocks[i]);
        }
        uint64_t tokens = (uint64_t)pages * r->space.tokens_per_page;
        r->stats.remote_hit_pages += (uint64_t)pages;
        r->stats.remote_hit_tokens += tokens;
        r->stats.remote_prefill_skipped_tokens += tokens;
        r->stats.remote_import_bytes += (uint64_t)pages * 2 * r->page_half;
        r->fetch_ns_per_byte = ewma(r->fetch_ns_per_byte,
            (double)(request->fetch_ns + s->remote_timing.cpu_stage_ns + s->remote_timing.cuda_sync_ns) /
            ((size_t)pages * r->page_bytes));
    } else {
        discard_pages(r, request);
        ++r->stats.remote_prefill_fallbacks;
        r->stats.remote_prefetch_failures += !!failed;
    }
    s->remote_request = NULL;
    s->remote_resume_ns = kvf_now_ns();
    s->remote_timing.kv_commit_ns += s->remote_resume_ns - start;
    free_request(r, request);
}

static void abandon(NvRemoteKV *r, NvSequence *s) {
    NvRemoteRequest *request = s->remote_request;
    atomic_store(&request->cancelled, 1);
    request->next = r->abandoned;
    r->abandoned = request;
    s->remote_request = NULL;
}

int nv_remote_poll(NvEngine *e, NvSequence *s) {
    NvRemoteKV *r = e->remote;
    NvRemoteRequest *request = s->remote_request;
#ifdef NANO_WITH_CUDA
    if (r->upload == request) {
        pthread_mutex_lock(&r->lock);
        int completed = request->upload_status;
        pthread_mutex_unlock(&r->lock);
        if (completed) {
            r->upload = NULL;
            s->remote_timing.cuda_sync_ns = request->upload_wait_ns;
            s->remote_timing.prefetch_queue_ns += request->upload_queue_ns;
            s->remote_timing.sched_resume_ns += kvf_now_ns() - request->upload_ready_ns;
            finish_import(r, s, request, completed > 0, completed < 0);
            return 1;
        }
    }
#endif
    if (!remaining_ms(request->deadline)) {
        abandon(r, s);
        ++r->stats.remote_prefetch_failures;
        ++r->stats.remote_prefill_fallbacks;
        s->remote_resume_ns = kvf_now_ns();
        return 1;
    }
    if (r->upload || !atomic_load(&request->done))
        return 0;

    ++r->stats.remote_lookup_requests;
    r->stats.remote_lookup_hits += request->matched != 0;
    s->remote_timing.dir_lookup_ns = request->lookup_ns;
    s->remote_timing.net_recv_ns = request->fetch_ns;
    s->remote_timing.prefetch_queue_ns = request->queued_ns;
    s->remote_timing.sched_resume_ns = kvf_now_ns() - request->ready_ns;
    s->remote_timing.data_requests = request->batches;
    if (request->status != KVF_OK || !request->matched) {
        finish_import(r, s, request, 0, request->status != KVF_OK);
        return 1;
    }
    s->remote_timing.received_bytes = request->matched * r->page_bytes;
    r->stats.remote_transfer_latency_ns += request->fetch_ns;
    ++r->stats.remote_transfer_samples;
    if (r->sample_count < r->sample_capacity)
        r->transfer_samples[r->sample_count++] = request->fetch_ns;

    uint64_t start = kvf_now_ns();
    int pages = (int)request->matched;
    if (!reserve_pages(&e->cache, request, pages)) {
        finish_import(r, s, request, 0, 1);
        return 1;
    }
    s->remote_timing.kv_commit_ns += kvf_now_ns() - start;
    start = kvf_now_ns();
#ifdef NANO_WITH_CUDA
    if (e->cache.cuda) {
        unsigned char *stage = nv_cuda_remote_stage(&e->cache, 2 * request->matched * r->page_half);
        if (stage) {
            for (int i = 0; i < pages; ++i) {
                const unsigned char *in = request->data + (size_t)i * r->page_bytes;
                memcpy(stage + (size_t)i * r->page_half, in, r->page_half);
                memcpy(stage + (size_t)(pages + i) * r->page_half, in + r->page_half, r->page_half);
            }
        }
        s->remote_timing.cpu_stage_ns = kvf_now_ns() - start;
        start = kvf_now_ns();
        if (stage && remaining_ms(request->deadline) &&
            nv_cuda_remote_upload(&e->cache, request->blocks, pages, r->page_half)) {
            s->remote_timing.cuda_h2d_ns = kvf_now_ns() - start;
            r->upload = request;
            pthread_mutex_lock(&r->lock);
            request->upload_queued_ns = kvf_now_ns();
            r->upload_work = request;
            pthread_cond_signal(&r->upload_changed);
            pthread_mutex_unlock(&r->lock);
            return 0;
        }
        finish_import(r, s, request, 0, 1);
        return 1;
    }
#endif
    for (int i = 0; i < pages; ++i)
        nv_cache_copy_block(&e->cache, request->blocks[i], request->data + (size_t)i * r->page_bytes,
                            r->page_half, 1);
    s->remote_timing.cpu_stage_ns = kvf_now_ns() - start;
    finish_import(r, s, request, 1, 0);
    return 1;
}

void nv_remote_cancel(NvEngine *e, NvSequence *s) {
    if (s->remote_request) {
        ++e->remote->stats.remote_prefetch_cancelled;
        abandon(e->remote, s);
    }
}

void nv_remote_reap(NvEngine *e) {
    NvRemoteKV *r = e->remote;
    NvRemoteRequest **link = &r->abandoned;
    while (*link) {
        NvRemoteRequest *request = *link;
        int done = atomic_load(&request->done);
        if (r->upload == request) {
            pthread_mutex_lock(&r->lock);
            done = request->upload_status != 0;
            pthread_mutex_unlock(&r->lock);
            if (done)
                r->upload = NULL;
        }
        if (done) {
            *link = request->next;
            discard_pages(r, request);
            free_request(r, request);
        } else
            link = &request->next;
    }
}

uint64_t nv_remote_deadline(const NvSequence *s) {
    return s->remote_request->deadline;
}

int nv_remote_upload_busy(const NvRemoteKV *r) {
    return r->upload != NULL;
}

void nv_remote_wait(NvRemoteKV *r, uint64_t deadline, int interrupt_fd) {
    struct pollfd fds[] = {{.fd = r->completion, .events = POLLIN},
                           {.fd = interrupt_fd, .events = POLLIN}};
    for (;;) {
        uint64_t now = kvf_now_ms();
        if (deadline && now >= deadline)
            return;
        int wait = deadline ? (int)(deadline - now) : -1;
        int ready = poll(fds, 2, wait);
        if (ready > 0 && (fds[0].revents & POLLIN)) {
            uint64_t count;
            if (read(fds[0].fd, &count, sizeof(count)) < 0 && errno == EINTR)
                continue;
        }
        if (ready >= 0 || errno != EINTR)
            return;
    }
}

void nv_engine_remote_stats(const NvEngine *e, NvRemoteStats *out) {
    *out = (NvRemoteStats){0};
    if (e->remote) {
        pthread_mutex_lock(&e->remote->lock);
        *out = e->remote->stats;
        pthread_mutex_unlock(&e->remote->lock);
        out->active_transport = e->remote->transport == KVF_TRANSPORT_TCP ? "TCP" : "RDMA_RSOCKET";
    }
}

const uint64_t *nv_engine_remote_take_transfer_samples(NvEngine *e, size_t *count) {
    NvRemoteKV *r = e->remote;
    *count = r ? r->sample_count : 0;
    if (!r)
        return NULL;
    r->sample_count = 0;
    return r->transfer_samples;
}

void nv_engine_remote_flush(NvEngine *e) {
    NvRemoteKV *r = e->remote;
    if (!r)
        return;
    pthread_mutex_lock(&r->lock);
    while (r->writers)
        pthread_cond_wait(&r->changed, &r->lock);
    pthread_mutex_unlock(&r->lock);
    nv_remote_reap(e);
}

void nv_remote_close(NvEngine *e) {
    NvRemoteKV *r = e->remote;
    for (int i = 0; i < e->num_requests; ++i)
        nv_remote_cancel(e, e->requests[i]);
    pthread_mutex_lock(&r->lock);
    r->stopping = 1;
    pthread_cond_broadcast(&r->changed);
#ifdef NANO_WITH_CUDA
    if (e->cache.cuda)
        pthread_cond_signal(&r->upload_changed);
#endif
    pthread_mutex_unlock(&r->lock);
    pthread_join(r->reader, NULL);
    pthread_join(r->publisher, NULL);
#ifdef NANO_WITH_CUDA
    if (e->cache.cuda) {
        pthread_join(r->uploader, NULL);
        pthread_cond_destroy(&r->upload_changed);
    }
#endif
    nv_remote_reap(e);
    pthread_cond_destroy(&r->changed);
    pthread_mutex_destroy(&r->lock);
    e->cache.remote = e->remote = NULL;
    destroy_remote(r);
}
