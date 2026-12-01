/* Ephemeral shared SSD cache. Metadata survives clients, never service restart.
 * Shard locks protect index/LRU/pins only; disk/network I/O holds no shard lock.
 * Network lanes own bounded buffers until queued work has actually drained. */
#define _POSIX_C_SOURCE 200809L
#include "kvfabric/cache_service.h"
#include "../control/socket.h"
#include "miniinfer/storage_backend.h"
#include "storage_internal.h"
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/eventfd.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define SHARDS 8u
#define CLIENTS 128u
enum { EMPTY, WRITING, READY };
typedef struct {
    kvf_page_key key;
    mi_storage_handle handle;
    mi_block_meta meta;
    uint64_t hash;
    unsigned state, refs, bad, crc, prev, next;
} entry;
typedef struct {
    pthread_mutex_t mutex;
    entry *entries;
    unsigned *map, count, buckets, head, tail;
} shard;
typedef struct job {
    struct job *next;
    kvf_page_key keys[KVF_MAX_BATCH_PAGES];
    kvf_uuid client;
    uint64_t deadline, queued;
    size_t bytes;
    unsigned count, write, client_slot;
    void *data;
    int done;
    kvf_status status;
    pthread_cond_t finished;
} job;
typedef struct {
    mi_storage_backend *backend;
    const char *mode;
    size_t slots, page_bytes;
    shard shard[SHARDS];
    pthread_mutex_t queue_lock;
    pthread_cond_t changed;
    job *head[2], *tail[2];
    struct { kvf_uuid id; unsigned active; size_t bytes; } clients[CLIENTS];
    unsigned queued, active, max_active, active_writes, max_writes, queue_capacity, client_limit;
    size_t client_bytes;
    unsigned burst, stop, io_count, started, lanes, keepalive_ms, timeout_ms;
    int event_mode, wake_fd;
    void *async_slots;
    pthread_t *threads;
    unsigned char **buffers;
    uint64_t started_ns;
    uint64_t epoch;
    char boot[33];
    int file_lock;
    atomic_uint_fast64_t hits, misses, writes, reused, evictions, corrupt, failures;
    atomic_uint_fast64_t rejected, completed, queue_ns, read_requests, write_requests, quota_rejected;
    atomic_uint_fast64_t connections, rpc_count, receive_ns, send_ns;
} service;
static volatile sig_atomic_t quitting;
static void quit(int sig) { (void)sig;quitting=1; }
static uint64_t hash_key(kvf_page_key k) {
    uint64_t h=UINT64_C(1469598103934665603);
    for(unsigned i=0;i<32;++i) { h=(h^k.space.bytes[i])*UINT64_C(1099511628211);h=(h^k.page.bytes[i])*UINT64_C(1099511628211); }
    return h;
}
static unsigned bucket(shard *s,uint64_t h) { return (unsigned)(h>>3)&(s->buckets-1); }
static unsigned find(shard *s,kvf_page_key key,uint64_t h) {
    unsigned i=bucket(s,h);
    for(unsigned n=0;n<s->buckets;++n,i=(i+1)&(s->buckets-1)) {
        unsigned v=s->map[i];if(!v) return 0;
        if(v!=UINT32_MAX && kvf_page_key_equal(s->entries[v].key,key)) return v;
    }
    return 0;
}
static void map_remove(shard *s,unsigned index) {
    unsigned mask=s->buckets-1, hole=bucket(s,s->entries[index].hash);
    while(s->map[hole]!=index)hole=(hole+1)&mask;
    /* Back-shift deletion keeps misses bounded under sustained eviction churn;
     * accumulating tombstones would eventually scan the entire table. */
    for(unsigned next=(hole+1)&mask;s->map[next];next=(next+1)&mask) {
        unsigned home=bucket(s,s->entries[s->map[next]].hash);
        if(((hole-home)&mask)<((next-home)&mask)) { s->map[hole]=s->map[next];hole=next; }
    }
    s->map[hole]=0;
}
static void map_insert(shard *s,unsigned index) {
    unsigned i=bucket(s,s->entries[index].hash);
    while(s->map[i])i=(i+1)&(s->buckets-1);
    s->map[i]=index;
}
static void touch(shard *s,unsigned i) {
    entry *e=&s->entries[i];if(s->head==i) return;
    if(e->prev) s->entries[e->prev].next=e->next;
    if(e->next) s->entries[e->next].prev=e->prev;
    if(s->tail==i) s->tail=e->prev;
    e->prev=0;e->next=s->head;if(s->head) s->entries[s->head].prev=i;
    s->head=i;if(!s->tail) s->tail=i;
}
static kvf_status storage_status(mi_status st) {
    return st==MI_OK?KVF_OK:st==MI_ECRC?KVF_CRC:st==MI_ENOMEM||st==MI_EBUSY?KVF_LIMIT:KVF_IO;
}
static int contains(service *c,kvf_page_key key,size_t bytes) {
    uint64_t h=hash_key(key);shard *s=&c->shard[h%SHARDS];pthread_mutex_lock(&s->mutex);
    unsigned i=find(s,key,h);entry *e=&s->entries[i];
    int found=i && e->state==READY && !e->bad && e->meta.size==bytes;
    if(found) touch(s,i);
    pthread_mutex_unlock(&s->mutex);return found;
}
typedef struct { shard *s;entry *e;mi_storage_handle handle;mi_block_meta meta; } page_op;
static kvf_status begin_page(service *c,kvf_page_key key,size_t bytes,void *data,int write,page_op *op) {
    memset(op,0,sizeof(*op));uint32_t crc=write?kvf_crc32c(data,bytes):0;
    uint64_t h=hash_key(key);shard *s=&c->shard[h%SHARDS];pthread_mutex_lock(&s->mutex);
    unsigned i=find(s,key,h);
    if(!write) {
        entry *e=&s->entries[i];
        if(!i || e->state!=READY || e->bad || e->meta.size!=bytes) {
            pthread_mutex_unlock(&s->mutex);atomic_fetch_add(&c->misses,1);return KVF_NOT_FOUND;
        }
        ++e->refs;touch(s,i);op->s=s;op->e=e;op->handle=e->handle;op->meta=e->meta;
        pthread_mutex_unlock(&s->mutex);return KVF_OK;
    }
    if(i) {
        entry *old=&s->entries[i];
        if(old->state==READY && !old->bad) {
            int same=old->meta.size==bytes && old->crc==crc;touch(s,i);pthread_mutex_unlock(&s->mutex);
            if(same)atomic_fetch_add(&c->reused,1);
            return same?KVF_OK:KVF_CONFLICT;
        }
        if(old->state==WRITING || old->refs){pthread_mutex_unlock(&s->mutex);return KVF_LIMIT;}
    } else {
        for(i=s->tail;i;i=s->entries[i].prev)if(s->entries[i].state!=WRITING && !s->entries[i].refs)break;
        if(!i){pthread_mutex_unlock(&s->mutex);return KVF_LIMIT;}
    }
    entry *e=&s->entries[i];
    if(e->state!=EMPTY) {
        mi_status st=mi_backend_release(c->backend,e->handle);
        if(st!=MI_OK){pthread_mutex_unlock(&s->mutex);return storage_status(st);}
        map_remove(s,i);atomic_fetch_add(&c->evictions,1);e->state=EMPTY;
    }
    mi_storage_handle handle=0;mi_status st=mi_backend_reserve(c->backend,bytes,&handle);
    if(st!=MI_OK){pthread_mutex_unlock(&s->mutex);return storage_status(st);}
    e->key=key;e->hash=h;e->handle=handle;e->state=WRITING;e->bad=0;e->crc=crc;
    e->meta=(mi_block_meta){.id=handle,.version=c->epoch,.location=MI_LOCATION_SSD,.size=bytes};
    map_insert(s,i);touch(s,i);op->s=s;op->e=e;op->handle=handle;op->meta=e->meta;
    pthread_mutex_unlock(&s->mutex);return KVF_OK;
}
static kvf_status end_page(service *c,page_op *op,int write,mi_status st) {
    pthread_mutex_lock(&op->s->mutex);entry *e=op->e;
    if(write) {
        if(st==MI_OK){e->state=READY;atomic_fetch_add(&c->writes,1);}
        else {map_remove(op->s,(unsigned)(e-op->s->entries));e->state=EMPTY;
            (void)mi_backend_release(c->backend,op->handle);atomic_fetch_add(&c->failures,1);}
    } else {
        --e->refs;if(st!=MI_OK)e->bad=1;
        if(st==MI_OK)atomic_fetch_add(&c->hits,1);
        else atomic_fetch_add(st==MI_ECRC?&c->corrupt:&c->failures,1);
    }
    pthread_mutex_unlock(&op->s->mutex);op->e=NULL;return storage_status(st);
}
static kvf_status transfer_page(service *c,kvf_page_key key,size_t bytes,void *data,int write) {
    page_op op;kvf_status st=begin_page(c,key,bytes,data,write,&op);
    if(st!=KVF_OK || !op.e)return st;
    mi_status io=write?mi_backend_write_record(c->backend,op.handle,&op.meta,data):
                      mi_backend_read_validated(c->backend,op.handle,&op.meta,data);
    return end_page(c,&op,write,io);
}
static void wake(service *c) {
    if(c->event_mode){uint64_t one=1;ssize_t n;do{n=write(c->wake_fd,&one,sizeof(one));}while(n<0 && errno==EINTR);}
}
static void *dispatch(void *arg) {
    service *c=arg;pthread_mutex_lock(&c->queue_lock);
    for(;;) {
        while(!c->stop && !c->head[0] && (!c->head[1] || c->active_writes>=c->max_writes))
            pthread_cond_wait(&c->changed,&c->queue_lock);
        if(c->stop && !c->queued) break;
        unsigned write=0;
        if(c->head[1] && c->active_writes<c->max_writes && (!c->head[0] || c->burst>=8)) write=1;
        if(!c->head[write]) { pthread_cond_wait(&c->changed,&c->queue_lock);continue; }
        job *j=c->head[write];c->head[write]=j->next;if(!c->head[write]) c->tail[write]=NULL;
        --c->queued;++c->active;c->active_writes+=write;
        if(c->active>c->max_active)c->max_active=c->active;
        c->burst=write?0:c->burst+1;
        pthread_mutex_unlock(&c->queue_lock);
        atomic_fetch_add(&c->queue_ns,kvf_now_ns()-j->queued);
        kvf_status st=KVF_OK;
        for(unsigned i=0;i<j->count && st==KVF_OK;++i) {
            if(kvf_now_ms()>=j->deadline) { st=KVF_TIMEOUT;break; }
            void *p=(char *)j->data+i*j->bytes;
            st=transfer_page(c,j->keys[i],j->bytes,p,(int)write);
        }
        pthread_mutex_lock(&c->queue_lock);
        --c->active;c->active_writes-=write;
        --c->clients[j->client_slot].active;c->clients[j->client_slot].bytes-=j->bytes*j->count;
        j->status=st;j->done=1;atomic_fetch_add(&c->completed,1);
        pthread_cond_signal(&j->finished);pthread_cond_signal(&c->changed);
    }
    pthread_mutex_unlock(&c->queue_lock);return NULL;
}
typedef struct {
    service *c;job *j;unsigned page;page_op op;mi_record_request *request;atomic_int ready;
    int pending;
} async_slot;
static void completed_io(void *arg) {
    async_slot *s=arg;atomic_store_explicit(&s->ready,1,memory_order_release);wake(s->c);
}
static void finish_job(service *c,job *j,kvf_status status) {
    pthread_mutex_lock(&c->queue_lock);--c->active;c->active_writes-=j->write;
    --c->clients[j->client_slot].active;c->clients[j->client_slot].bytes-=j->bytes*j->count;
    j->status=status;j->done=1;atomic_fetch_add(&c->completed,1);
    pthread_cond_signal(&j->finished);pthread_mutex_unlock(&c->queue_lock);
}
static int init_async(service *c) {
    async_slot *slots=calloc(c->io_count,sizeof(*slots));if(!slots)return 0;
    for(unsigned i=0;i<c->io_count;++i) {
        slots[i].c=c;slots[i].request=mi_record_request_create();atomic_init(&slots[i].ready,0);
        if(!slots[i].request){for(unsigned j=0;j<i;++j)mi_record_request_destroy(slots[j].request);free(slots);return 0;}
    }
    c->async_slots=slots;return 1;
}
static void *dispatch_events(void *arg) {
    service *c=arg;async_slot *slots=c->async_slots;
    for(;;) {
        int busy=0;
        for(unsigned i=0;i<c->io_count;++i) {
            async_slot *s=&slots[i];
            if(!s->j) {
                pthread_mutex_lock(&c->queue_lock);unsigned w=0;
                if(c->head[1] && c->active_writes<c->max_writes && (!c->head[0] || c->burst>=8))w=1;
                job *j=c->head[w];
                if(j && (!w || c->active_writes<c->max_writes)) {
                    c->head[w]=j->next;if(!c->head[w])c->tail[w]=NULL;
                    --c->queued;++c->active;c->active_writes+=w;c->burst=w?0:c->burst+1;
                    if(c->active>c->max_active)c->max_active=c->active;
                    s->j=j;s->page=0;atomic_fetch_add(&c->queue_ns,kvf_now_ns()-j->queued);
                }
                pthread_mutex_unlock(&c->queue_lock);
            }
            if(!s->j)continue;
            job *j=s->j;kvf_status st=KVF_OK;
            if(s->pending) {
                if(!atomic_load_explicit(&s->ready,memory_order_acquire))continue;
                st=end_page(c,&s->op,(int)j->write,mi_backend_record_finish(s->request));s->pending=0;
                if(st==KVF_OK)++s->page;
            }
            while(st==KVF_OK && s->page<j->count) {
                if(kvf_now_ms()>=j->deadline){st=KVF_TIMEOUT;break;}
                void *data=(char *)j->data+s->page*j->bytes;
                if(!s->op.e){st=begin_page(c,j->keys[s->page],j->bytes,data,(int)j->write,&s->op);
                    if(st!=KVF_OK)break;
                    if(!s->op.e){++s->page;continue;}}
                atomic_store_explicit(&s->ready,0,memory_order_release);
                mi_status io=mi_backend_record_submit(s->request,c->backend,s->op.handle,&s->op.meta,data,(int)j->write,completed_io,s);
                if(io==MI_EBUSY)break; /* Completion of another slot wakes retries. */
                if(io!=MI_OK){st=end_page(c,&s->op,(int)j->write,io);break;}
                s->pending=1;break;
            }
            if(st!=KVF_OK || s->page==j->count) {
                /* A deadline can expire while waiting for a backend pool slot. */
                if(s->op.e)end_page(c,&s->op,(int)j->write,MI_EBUSY);
                finish_job(c,j,st);s->j=NULL;busy=1;
            }
        }
        pthread_mutex_lock(&c->queue_lock);int stop=c->stop && !c->queued && !c->active;pthread_mutex_unlock(&c->queue_lock);
        if(stop)break;
        if(busy)continue;
        struct pollfd p={.fd=c->wake_fd,.events=POLLIN};
        if(poll(&p,1,100)>0){uint64_t value;while(read(c->wake_fd,&value,sizeof(value))<0 && errno==EINTR){}}
    }
    return NULL;
}
static kvf_status enqueue(service *c,job *j) {
    pthread_cond_init(&j->finished,NULL);pthread_mutex_lock(&c->queue_lock);
    unsigned client=CLIENTS;
    for(unsigned i=0;i<CLIENTS;++i) if(c->clients[i].active && kvf_uuid_equal(c->clients[i].id,j->client)) { client=i;break; }
    if(client==CLIENTS) for(unsigned i=0;i<CLIENTS;++i) if(!c->clients[i].active) { client=i;c->clients[i].id=j->client;break; }
    size_t bytes=j->bytes*j->count;
    int quota=client==CLIENTS || c->clients[client].active>=c->client_limit || bytes>c->client_bytes ||
        c->clients[client].bytes>c->client_bytes-bytes;
    if(c->stop || c->queued>=c->queue_capacity || quota) {
        atomic_fetch_add(&c->rejected,1);if(quota)atomic_fetch_add(&c->quota_rejected,1);
        pthread_mutex_unlock(&c->queue_lock);pthread_cond_destroy(&j->finished);return KVF_LIMIT;
    }
    j->client_slot=client;++c->clients[client].active;c->clients[client].bytes+=bytes;
    unsigned w=j->write;j->queued=kvf_now_ns();
    if(c->tail[w]) c->tail[w]->next=j;else c->head[w]=j;c->tail[w]=j;++c->queued;
    /* One newly queued job needs one waiter, not every I/O thread. */
    pthread_cond_signal(&c->changed);wake(c);
    /* Even a disconnected client cannot release buffers while accepted I/O runs. */
    while(!j->done) pthread_cond_wait(&j->finished,&c->queue_lock);
    pthread_mutex_unlock(&c->queue_lock);pthread_cond_destroy(&j->finished);return j->status;
}
#define A(field) ((unsigned long long)atomic_load(&c->field))
static size_t stats(service *c,void *buffer,size_t capacity) {
    mi_storage_metrics m;mi_backend_get_metrics(c->backend,&m);
    struct timespec cpu;clock_gettime(CLOCK_PROCESS_CPUTIME_ID,&cpu);
    pthread_mutex_lock(&c->queue_lock);
    int n=snprintf(buffer,capacity,"{\"boot\":\"%s\",\"backend\":\"%s\",\"page_bytes\":%zu,\"capacity_pages\":%zu,"
        "\"event_mode\":%d,\"shards\":%u,\"io_workers\":%u,\"write_workers\":%u,\"queue_capacity\":%u,\"queued\":%u,\"active\":%u,\"max_active\":%u,"
        "\"read_pages\":%llu,\"misses\":%llu,\"written_pages\":%llu,\"reused_pages\":%llu,\"evictions\":%llu,"
        "\"crc_failures\":%llu,\"io_failures\":%llu,\"rejected\":%llu,\"quota_rejected\":%llu,\"completed\":%llu,"
        "\"queue_ns\":%llu,\"read_requests\":%llu,\"write_requests\":%llu,\"io_ns\":%llu,\"crc_ns\":%llu,\"host_copy_ns\":%llu,"
        "\"connections\":%llu,\"rpc_count\":%llu,\"receive_ns\":%llu,\"send_ns\":%llu,\"cpu_ms\":%.3f,\"uptime_ms\":%.3f}",c->boot,c->mode,c->page_bytes,c->slots,c->event_mode,SHARDS,c->io_count,c->max_writes,
        c->queue_capacity,c->queued,c->active,c->max_active,A(hits),A(misses),A(writes),A(reused),A(evictions),A(corrupt),A(failures),
        A(rejected),A(quota_rejected),A(completed),A(queue_ns),A(read_requests),A(write_requests),
        (unsigned long long)m.io_ns,(unsigned long long)m.crc_ns,(unsigned long long)m.host_copy_ns,
        A(connections),A(rpc_count),A(receive_ns),A(send_ns),cpu.tv_sec*1000.+cpu.tv_nsec/1e6,(kvf_now_ns()-c->started_ns)/1e6);
    pthread_mutex_unlock(&c->queue_lock);return n>0 && (size_t)n<capacity?(size_t)n:0;
}
static void handle(void *context,unsigned lane,mi_remote_socket socket,uint64_t deadline) {
    service *c=context;unsigned char *buf=c->buffers[lane];kvf_frame f;
    atomic_fetch_add(&c->connections,1);
    for(unsigned requests=0;requests<256 && !quitting;++requests) {
    uint64_t wire_start=kvf_now_ns();
    kvf_status st=kvf_socket_recv_frame(socket,&f,buf,KVF_MAX_BATCH_BYTES,deadline,NULL);
    if(st!=KVF_OK || f.response) return;
    atomic_fetch_add(&c->receive_ns,kvf_now_ns()-wire_start);atomic_fetch_add(&c->rpc_count,1);
    size_t result=0;
    if(f.opcode==KVF_CACHE_STATS && !f.size) result=stats(c,buf,KVF_METADATA_BYTES);
    else if(f.opcode>=KVF_CACHE_LOOKUP && f.opcode<=KVF_CACHE_GET) {
        kvf_reader r={.buffer=buf,.size=f.size};kvf_hash space;job j={0};
        kvf_get_bytes(&r,&space,32);kvf_get_bytes(&r,&j.client,16);
        j.bytes=kvf_get_u32(&r);j.count=kvf_get_u32(&r);uint32_t timeout=kvf_get_u32(&r);
        unsigned max=f.opcode==KVF_CACHE_LOOKUP?KVF_MAX_LOOKUP:KVF_MAX_BATCH_PAGES;
        kvf_hash keys[KVF_MAX_LOOKUP];
        if(r.failed || !j.bytes || j.bytes%4096 || j.bytes>c->page_bytes || !j.count || j.count>max ||
            !timeout || kvf_uuid_zero(j.client) || kvf_hash_zero(space) ||
            (f.opcode!=KVF_CACHE_LOOKUP && j.bytes*j.count>KVF_MAX_BATCH_BYTES)) st=KVF_INVALID;
        else {
            kvf_get_bytes(&r,keys,32*j.count);
            size_t payload=f.opcode==KVF_CACHE_PUT?j.bytes*j.count:0;
            if(r.failed || r.offset+payload!=r.size) st=KVF_INVALID;
            else if(f.opcode==KVF_CACHE_LOOKUP) {
                unsigned found=0;while(found<j.count && contains(c,(kvf_page_key){space,keys[found]},j.bytes)) ++found;
                kvf_writer w={.buffer=buf,.capacity=4};kvf_put_u32(&w,found);result=w.size;
            } else {
                for(unsigned i=0;i<j.count;++i) j.keys[i]=(kvf_page_key){space,keys[i]};
                j.write=f.opcode==KVF_CACHE_PUT;j.data=j.write?buf+r.offset:buf;
                j.deadline=kvf_now_ms()+timeout;if(j.deadline>deadline) j.deadline=deadline;
                atomic_fetch_add(j.write?&c->write_requests:&c->read_requests,1);
                st=enqueue(c,&j);
                if(st==KVF_OK) {
                    if(j.write) { kvf_writer w={.buffer=buf,.capacity=4};kvf_put_u32(&w,j.count);result=w.size; }
                    else result=j.bytes*j.count;
                }
            }
        }
    } else st=KVF_PROTOCOL;
    f.response=1;f.status=st;f.size=st==KVF_OK?(uint32_t)result:0;
    wire_start=kvf_now_ns();st=kvf_socket_send_frame(socket,f,buf,deadline);
    atomic_fetch_add(&c->send_ns,kvf_now_ns()-wire_start);
    if(st!=KVF_OK || !c->keepalive_ms || quitting)return;
    if(remote_wait(socket,POLLIN,kvf_now_ms()+c->keepalive_ms)!=KVF_OK)return;
    deadline=kvf_now_ms()+c->timeout_ms;
    }
}
static uint64_t number(const char *s) {
    char *end;errno=0;unsigned long long n=strtoull(s,&end,10);
    if(!*s || *s=='-' || errno || *end) { fprintf(stderr,"invalid number: %s\n",s);exit(2); }return n;
}
static unsigned u_number(const char *s) {
    uint64_t n=number(s);if(n>UINT_MAX){fprintf(stderr,"number too large: %s\n",s);exit(2);}return (unsigned)n;
}
static void cleanup(service *c,kvf_server *server,unsigned initialized,int report) {
    kvf_server_stop(server);
    pthread_mutex_lock(&c->queue_lock);c->stop=1;pthread_cond_broadcast(&c->changed);wake(c);pthread_mutex_unlock(&c->queue_lock);
    for(unsigned i=0;i<c->started;++i)pthread_join(c->threads[i],NULL);
    if(report){char json[8192];stats(c,json,sizeof(json));printf("%s\n",json);}
    for(unsigned k=0;k<initialized;++k) {
        shard *s=&c->shard[k];
        if(s->entries)for(unsigned i=1;i<=s->count;++i)if(s->entries[i].state!=EMPTY)(void)mi_backend_release(c->backend,s->entries[i].handle);
        free(s->entries);free(s->map);pthread_mutex_destroy(&s->mutex);
    }
    if(c->async_slots){async_slot *slots=c->async_slots;
        for(unsigned i=0;i<c->io_count;++i)mi_record_request_destroy(slots[i].request);
        free(slots);}
    mi_backend_destroy(c->backend);
    if(c->file_lock>=0)close(c->file_lock);
    if(c->buffers)for(unsigned i=0;i<c->lanes;++i)free(c->buffers[i]);
    if(c->wake_fd>=0)close(c->wake_fd);
    free(c->buffers);free(c->threads);pthread_cond_destroy(&c->changed);pthread_mutex_destroy(&c->queue_lock);
}
int main(int argc,char **argv) {
    const char *backend="uring",*target=NULL,*bdev="Samsungn1",*listen="127.0.0.1:9100",*mask="0x4";
    kvf_transport transport=KVF_TRANSPORT_TCP;
    uint64_t capacity=134217728,offset=0;unsigned depth=16,no_huge=0,raw=0,timeout=3000;
    service c={.page_bytes=589824,.lanes=16,.io_count=8,.queue_capacity=32,.client_limit=4,.client_bytes=16*1024*1024,.file_lock=-1,.keepalive_ms=20,.wake_fd=-1,.event_mode=2};
    static const struct option opts[]={
        {"backend",1,0,'b'},{"transport",1,0,'N'},{"target",1,0,'t'},{"bdev",1,0,'d'},{"listen",1,0,'l'},
        {"capacity",1,0,'c'},{"offset",1,0,'o'},{"page-bytes",1,0,'p'},{"depth",1,0,'q'},
        {"lanes",1,0,'n'},{"io-workers",1,0,'w'},{"write-workers",1,0,'W'},
        {"queue",1,0,'Q'},{"client-limit",1,0,'C'},{"client-bytes",1,0,'B'},
        {"completion-mode",1,0,'E'},{"keepalive-ms",1,0,'K'},{"timeout-ms",1,0,'T'},{"reactor-mask",1,0,'m'},{"no-huge",0,0,'H'},{"raw",0,0,'R'},{0}};
    int opt;while((opt=getopt_long(argc,argv,"",opts,NULL))!=-1) switch(opt) {
        case 'b':backend=optarg;break;case 't':target=optarg;break;case 'd':bdev=optarg;break;case 'l':listen=optarg;break;
        case 'N':
            if(!strcmp(optarg,"rdma"))transport=KVF_TRANSPORT_RDMA_RSOCKET;
            else if(!strcmp(optarg,"tcp"))transport=KVF_TRANSPORT_TCP;
            else { fprintf(stderr,"cache transport must be tcp or rdma\n");return 2; }
            break;
        case 'c':capacity=number(optarg);break;case 'o':offset=number(optarg);break;case 'p':c.page_bytes=number(optarg);break;
        case 'q':depth=u_number(optarg);break;case 'n':c.lanes=u_number(optarg);break;
        case 'w':c.io_count=u_number(optarg);break;case 'W':c.max_writes=u_number(optarg);break;
        case 'Q':c.queue_capacity=u_number(optarg);break;case 'C':c.client_limit=u_number(optarg);break;
        case 'B':c.client_bytes=number(optarg);break;case 'T':timeout=u_number(optarg);break;
        case 'E':if(strcmp(optarg,"event") && strcmp(optarg,"threaded") && strcmp(optarg,"auto"))return 2;c.event_mode=!strcmp(optarg,"auto")?2:!strcmp(optarg,"event");break;case 'K':c.keepalive_ms=u_number(optarg);break;case 'm':mask=optarg;break;case 'H':no_huge=1;break;case 'R':raw=1;break;default:return 2;
    }
    if(transport==KVF_TRANSPORT_RDMA_RSOCKET) {
        const char *why=remote_rdma_unavailable();
        if(why){fprintf(stderr,"cache RDMA unavailable: %s\n",why);return 1;}
    }
    if(c.event_mode==2)c.event_mode=!strcmp(backend,"spdk");
    c.timeout_ms=timeout;
    if(c.keepalive_ms>1000)return 2;
    if(!target || !c.page_bytes || c.page_bytes%4096 || c.page_bytes>KVF_CACHE_MAX_PAGE_BYTES || !capacity || capacity%4096 ||
        offset%4096 || capacity/(c.page_bytes+4096)<SHARDS || capacity/(c.page_bytes+4096)>1000000 ||
        !c.lanes || c.lanes>128 || c.io_count<2 || c.io_count>64 || !depth || depth>128 || !c.queue_capacity ||
        c.queue_capacity>1024 || !c.client_limit || !c.client_bytes || !timeout || timeout>30000 ||
        (raw && strcmp(backend,"uring"))) {
        fprintf(stderr,"Usage: kvf-cache-service --backend uring|spdk --target FILE|SPDK_JSON [--transport tcp|rdma] [--raw --offset N] [--page-bytes N --capacity N --depth N --listen IPv4:port]\n");return 2;
    }
    if(!c.max_writes)c.max_writes=c.io_count/2;
    if(c.max_writes>=c.io_count)return 2;
    kvf_endpoint ep;kvf_server *server=NULL;
    if(kvf_endpoint_parse(listen,&ep)!=KVF_OK)return 2;
    kvf_uuid boot;if(kvf_uuid_new(&boot)!=KVF_OK)return 1;
    /* Backend slot generations restart with the process. Bind record versions
     * to this boot as well, so a valid old record cannot alias a fresh slot. */
    for(unsigned i=0;i<8;++i)c.epoch=(c.epoch<<8)|boot.bytes[i];
    if(!c.epoch)c.epoch=1;
    mi_status st;
    if(!strcmp(backend,"spdk")) st=mi_ssd_spdk_backend_create_ex((mi_spdk_config){.json_config=target,.bdev_name=bdev,
        .reactor_mask=mask,.offset_bytes=offset,.capacity_bytes=capacity,.no_huge=(int)no_huge,.no_pci=(int)no_huge,
        .iova_mode=no_huge?NULL:"va",.base_virtaddr=no_huge?0:UINT64_C(0x2000000000)},
        (mi_spdk_options){.queue_depth=depth,.buffer_count=depth,.submit_batch=depth,.max_transfer_bytes=1024*1024},
        c.page_bytes,MI_SSD_VERIFY_ON_READ,&c.backend);
    else if(!strcmp(backend,"uring")) {
        if(raw)st=mi_ssd_raw_uring_backend_create(target,offset,capacity,c.page_bytes,MI_SSD_VERIFY_ON_READ,depth,-1,3,&c.backend);
        else if(offset) return 2;
        else {
            c.file_lock=open(target,O_RDWR|O_CREAT|O_CLOEXEC|O_NOFOLLOW,0600);struct stat sb;
            if(c.file_lock<0 || fstat(c.file_lock,&sb) || !S_ISREG(sb.st_mode) || flock(c.file_lock,LOCK_EX|LOCK_NB)) {
                if(c.file_lock>=0)close(c.file_lock);
                fprintf(stderr,"cache file must be a private regular file owned by one service\n");return 1;
            }
            st=mi_ssd_direct_backend_create(target,c.page_bytes,capacity,MI_SSD_VERIFY_ON_READ,depth,-1,&c.backend);
        }
        if(st==MI_OK && strcmp(mi_ssd_file_io_name(c.backend),"direct-uring-fixed")) { mi_backend_destroy(c.backend);return 1; }
    } else return 2;
    if(st!=MI_OK) { if(c.file_lock>=0)close(c.file_lock);fprintf(stderr,"cache backend: %s\n",mi_status_string(st));return 1; }
    c.mode=backend;c.slots=capacity/mi_backend_allocation_bytes(c.backend,c.page_bytes);c.started_ns=kvf_now_ns();
    for(unsigned i=0;i<16;++i)snprintf(c.boot+2*i,3,"%02x",boot.bytes[i]);
    pthread_mutex_init(&c.queue_lock,NULL);pthread_cond_init(&c.changed,NULL);
    unsigned initialized=0;
    for(unsigned k=0;k<SHARDS;++k) {
        shard *s=&c.shard[k];s->count=(unsigned)(c.slots/SHARDS+(k<c.slots%SHARDS));s->buckets=2;
        while(s->buckets<2*s->count)s->buckets*=2;
        pthread_mutex_init(&s->mutex,NULL);++initialized;s->entries=calloc(s->count+1,sizeof(entry));s->map=calloc(s->buckets,sizeof(unsigned));
        if(!s->entries || !s->map)goto failed;
        s->head=1;s->tail=s->count;
        for(unsigned i=1;i<=s->count;++i){s->entries[i].prev=i-1;s->entries[i].next=i<s->count?i+1:0;}
    }
    c.buffers=calloc(c.lanes,sizeof(*c.buffers));c.threads=calloc(c.io_count,sizeof(*c.threads));
    if(!c.buffers || !c.threads)goto failed;
    for(unsigned i=0;i<c.lanes;++i)if(!(c.buffers[i]=malloc(KVF_MAX_BATCH_BYTES)))goto failed;
    if(c.event_mode){c.wake_fd=eventfd(0,EFD_CLOEXEC|EFD_NONBLOCK);if(c.wake_fd<0 || !init_async(&c))goto failed;
        if(pthread_create(&c.threads[0],NULL,dispatch_events,&c))goto failed;
        c.started=1;
    } else for(unsigned i=0;i<c.io_count;++i) { if(pthread_create(&c.threads[i],NULL,dispatch,&c))goto failed;++c.started; }
    kvf_status ks=kvf_socket_server_start(ep,transport,c.lanes,timeout,handle,&c,&server);
    if(ks!=KVF_OK){fprintf(stderr,"cache listener: %s\n",kvf_status_string(ks));goto failed;}
    signal(SIGINT,quit);signal(SIGTERM,quit);ep=kvf_server_endpoint(server);
    printf("READY %u.%u.%u.%u:%u backend=%s boot=%s pages=%zu transport=%s\n",ep.ipv4[0],ep.ipv4[1],ep.ipv4[2],ep.ipv4[3],ep.port,backend,c.boot,c.slots,
        transport==KVF_TRANSPORT_TCP?"tcp":"rdma");fflush(stdout);
    while(!quitting)nanosleep(&(struct timespec){.tv_nsec=100000000},NULL);
    cleanup(&c,server,initialized,1);return 0;
failed:
    cleanup(&c,server,initialized,0);return 1;
}
