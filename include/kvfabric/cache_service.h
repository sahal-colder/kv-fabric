#ifndef KVFABRIC_CACHE_SERVICE_H
#define KVFABRIC_CACHE_SERVICE_H
#include "wire.h"
#ifdef __cplusplus
extern "C" {
#endif
enum { KVF_CACHE_MAX_PAGE_BYTES = 1024 * 1024 };
/* Stateless bounded RPCs, safe for independent scheduler/publisher threads.
 * GET copies into data only after a complete successful framed/CRC response.
 * A timed-out PUT may have committed: retries are idempotent. */
kvf_status kvf_cache_call(const char *endpoint, kvf_opcode opcode,
    const kvf_uuid *client, const kvf_hash *space, uint32_t page_bytes,
    const kvf_hash *keys, size_t pages, uint32_t timeout_ms, void *data, size_t *matched);
kvf_status kvf_cache_stats(const char *endpoint, uint32_t timeout_ms,
    void *json, size_t capacity, size_t *size);
/* Reusable bounded per-Worker client. Each lane has a private socket and buffers.
 * Callers stop new calls before destroy; destroy drains already active calls. */
typedef struct kvf_cache_client kvf_cache_client;
enum { KVF_CACHE_REUSE_CONNECTION=1, KVF_CACHE_REUSE_BUFFERS=2 };
kvf_status kvf_cache_client_create(const char *endpoint,unsigned flags,unsigned lanes,kvf_cache_client **out);
kvf_status kvf_cache_client_create_transport(const char *endpoint, unsigned flags, unsigned lanes,
    kvf_transport transport, kvf_cache_client **out);
/* Same STATS RPC as kvf_cache_stats, using the selected network transport. */
kvf_status kvf_cache_stats_transport(const char *endpoint, kvf_transport transport,
    uint32_t timeout_ms, void *json, size_t capacity, size_t *size);
kvf_status kvf_cache_client_call(kvf_cache_client *,kvf_opcode,const kvf_uuid *,const kvf_hash *,
    uint32_t,const kvf_hash *,size_t,uint32_t,void *,size_t *);
kvf_status kvf_cache_client_stats(kvf_cache_client *,void *,size_t,size_t *);
void kvf_cache_client_destroy(kvf_cache_client *);
#ifdef __cplusplus
}
#endif
#endif
