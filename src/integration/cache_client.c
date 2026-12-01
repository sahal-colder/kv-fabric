#define _POSIX_C_SOURCE 200809L
#include "kvfabric/cache_service.h"
#include "../control/socket.h"
#include <errno.h>
#include <time.h>
#include <stdlib.h>
#include <string.h>

kvf_status kvf_cache_call(const char *address, kvf_opcode op,
    const kvf_uuid *client, const kvf_hash *space, uint32_t bytes,
    const kvf_hash *keys, size_t count, uint32_t timeout, void *data, size_t *matched) {
    if (matched) *matched=0;
    if (!address || !client || kvf_uuid_zero(*client) || !space || !keys || !bytes ||
        bytes%4096 || bytes>KVF_CACHE_MAX_PAGE_BYTES || !count || !timeout ||
        (op!=KVF_CACHE_LOOKUP && op!=KVF_CACHE_PUT && op!=KVF_CACHE_GET) ||
        count>(op==KVF_CACHE_LOOKUP?KVF_MAX_LOOKUP:KVF_MAX_BATCH_PAGES) ||
        (op!=KVF_CACHE_LOOKUP && !data)) return KVF_INVALID;
    size_t meta=60+32*count, payload=op==KVF_CACHE_LOOKUP?0:bytes*count;
    if (payload>KVF_MAX_BATCH_BYTES-meta) return KVF_LIMIT;
    size_t request_bytes=meta+(op==KVF_CACHE_PUT?payload:0);
    unsigned char *request=malloc(request_bytes), *reply=malloc(op==KVF_CACHE_GET?payload:4);
    if (!request || !reply) { free(request);free(reply);return KVF_LIMIT; }
    kvf_writer w={.buffer=request,.capacity=request_bytes};
    kvf_put_bytes(&w,space,32);kvf_put_bytes(&w,client,16);
    kvf_put_u32(&w,bytes);kvf_put_u32(&w,(uint32_t)count);kvf_put_u32(&w,timeout);
    kvf_put_bytes(&w,keys,32*count);
    if(op==KVF_CACHE_PUT) kvf_put_bytes(&w,data,payload);
    kvf_endpoint endpoint;size_t received=0;
    kvf_status st=kvf_endpoint_parse(address,&endpoint);
    if(st==KVF_OK) st=kvf_rpc(endpoint,op,&w,reply,op==KVF_CACHE_GET?payload:4,&received,timeout);
    if(st==KVF_OK) {
        if(op==KVF_CACHE_GET) {
            if(received!=payload) st=KVF_PROTOCOL;
            else memcpy(data,reply,payload);
        } else {
            kvf_reader r={.buffer=reply,.size=received};uint32_t n=kvf_get_u32(&r);
            if(!kvf_reader_done(&r) || n>count) st=KVF_PROTOCOL;
            else if(matched) *matched=n;
        }
    }
    free(reply);free(request);return st;
}
kvf_status kvf_cache_stats(const char *address,uint32_t timeout,void *json,size_t capacity,size_t *size) {
    return kvf_cache_stats_transport(address,KVF_TRANSPORT_TCP,timeout,json,capacity,size);
}

/* Bounded reusable lanes: one socket and two grow-only buffers per active RPC.
 * No fd is shared by concurrent calls; complete GET remains atomic to the caller. */
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
typedef struct { mi_remote_socket socket; int busy; unsigned char *request,*reply; size_t request_capacity,reply_capacity; } cache_lane;
struct kvf_cache_client {
    kvf_endpoint endpoint;
    kvf_transport transport;
    pthread_mutex_t mutex;
    pthread_cond_t changed;
    unsigned flags,lanes,active,closing;
    atomic_uint_fast64_t calls,connections,allocations,retries,pool_ns,connect_ns,allocation_ns,encode_ns,rpc_ns,crc_ns,copy_ns;
    cache_lane lane[];
};
#define ADD(c,field,value) atomic_fetch_add_explicit(&(c)->field,(value),memory_order_relaxed)
kvf_status kvf_cache_client_create(const char *address,unsigned flags,unsigned lanes,kvf_cache_client **out) {
    return kvf_cache_client_create_transport(address,flags,lanes,KVF_TRANSPORT_TCP,out);
}
kvf_status kvf_cache_client_create_transport(const char *address,unsigned flags,unsigned lanes,
    kvf_transport transport,kvf_cache_client **out) {
    if(!out || !address || flags>3 || !lanes || lanes>16 ||
       (transport!=KVF_TRANSPORT_TCP && transport!=KVF_TRANSPORT_RDMA_RSOCKET))return KVF_INVALID;
    *out=NULL;kvf_endpoint ep;kvf_status st=kvf_endpoint_parse(address,&ep);
    if(st!=KVF_OK || !ep.port)return KVF_INVALID;
    if(transport==KVF_TRANSPORT_RDMA_RSOCKET && remote_rdma_unavailable())return KVF_UNAVAILABLE;
    kvf_cache_client *c=calloc(1,sizeof(*c)+lanes*sizeof(cache_lane));if(!c)return KVF_LIMIT;
    c->endpoint=ep;c->flags=flags;c->lanes=lanes;c->transport=transport;
    for(unsigned i=0;i<lanes;++i)c->lane[i].socket.fd=-1;
    if(pthread_mutex_init(&c->mutex,NULL)){free(c);return KVF_IO;}
    pthread_condattr_t attr;pthread_condattr_init(&attr);pthread_condattr_setclock(&attr,CLOCK_MONOTONIC);
    int error=pthread_cond_init(&c->changed,&attr);pthread_condattr_destroy(&attr);
    if(error){pthread_mutex_destroy(&c->mutex);free(c);return KVF_IO;}
    *out=c;return KVF_OK;
}
static int grow(kvf_cache_client *c,unsigned char **data,size_t *capacity,size_t bytes) {
    if(*capacity>=bytes)return 1;
    unsigned char *p=realloc(*data,bytes);if(!p)return 0;
    *data=p;*capacity=bytes;ADD(c,allocations,1);return 1;
}
kvf_status kvf_cache_client_call(kvf_cache_client *c,kvf_opcode op,
    const kvf_uuid *client,const kvf_hash *space,uint32_t bytes,const kvf_hash *keys,
    size_t count,uint32_t timeout,void *data,size_t *matched) {
    if(matched)*matched=0;
    if(!c || !client || kvf_uuid_zero(*client) || !space || !keys || !bytes || bytes%4096 || bytes>KVF_CACHE_MAX_PAGE_BYTES || !count || !timeout ||
       (op!=KVF_CACHE_LOOKUP && op!=KVF_CACHE_PUT && op!=KVF_CACHE_GET) ||
       count>(op==KVF_CACHE_LOOKUP?KVF_MAX_LOOKUP:KVF_MAX_BATCH_PAGES) ||
       (op!=KVF_CACHE_LOOKUP && !data))return KVF_INVALID;
    size_t meta=60+32*count,payload=op==KVF_CACHE_LOOKUP?0:(size_t)bytes*count;
    if(payload>KVF_MAX_BATCH_BYTES-meta)return KVF_LIMIT;
    uint64_t deadline=kvf_now_ms()+timeout,t=kvf_now_ns();
    pthread_mutex_lock(&c->mutex);cache_lane *l=NULL;
    if(c->closing){pthread_mutex_unlock(&c->mutex);return KVF_IO;}
    ++c->active;
    struct timespec until={.tv_sec=(time_t)(deadline/1000),.tv_nsec=(long)(deadline%1000)*1000000};
    while(!c->closing && !l) {
        for(unsigned i=0;i<c->lanes;++i)if(!c->lane[i].busy){l=&c->lane[i];l->busy=1;break;}
        if(!l && pthread_cond_timedwait(&c->changed,&c->mutex,&until)==ETIMEDOUT)break;
    }
    if(!l){int closed=c->closing;--c->active;pthread_cond_broadcast(&c->changed);pthread_mutex_unlock(&c->mutex);return closed?KVF_IO:KVF_TIMEOUT;}
    pthread_mutex_unlock(&c->mutex);
    ADD(c,pool_ns,kvf_now_ns()-t);ADD(c,calls,1);
    t=kvf_now_ns();size_t reqbytes=meta+(op==KVF_CACHE_PUT?payload:0),repbytes=op==KVF_CACHE_GET?payload:4;
    kvf_status st=KVF_LIMIT;
    if(!grow(c,&l->request,&l->request_capacity,reqbytes)||!grow(c,&l->reply,&l->reply_capacity,repbytes))goto done;
    ADD(c,allocation_ns,kvf_now_ns()-t);t=kvf_now_ns();
    kvf_writer w={.buffer=l->request,.capacity=reqbytes};
    kvf_put_bytes(&w,space,32);kvf_put_bytes(&w,client,16);kvf_put_u32(&w,bytes);
    kvf_put_u32(&w,(uint32_t)count);kvf_put_u32(&w,timeout);kvf_put_bytes(&w,keys,32*count);
    if(op==KVF_CACHE_PUT)kvf_put_bytes(&w,data,payload);
    ADD(c,encode_ns,kvf_now_ns()-t);
    for(unsigned attempt=0;attempt<2;++attempt) {
        int reused=l->socket.fd>=0;
        if(l->socket.fd<0){t=kvf_now_ns();st=remote_connect(c->endpoint,c->transport,deadline,&l->socket);ADD(c,connect_ns,kvf_now_ns()-t);
            if(st!=KVF_OK)break;
            ADD(c,connections,1);}
        size_t received=0;kvf_receive_timing timing={0};t=kvf_now_ns();
        st=kvf_socket_rpc(l->socket,op,&w,l->reply,repbytes,&received,deadline,&timing);
        ADD(c,rpc_ns,kvf_now_ns()-t);ADD(c,crc_ns,timing.crc_verify_ns);
        if(st==KVF_OK) {
            if(op==KVF_CACHE_GET){if(received!=payload)st=KVF_PROTOCOL;
                else {t=kvf_now_ns();memcpy(data,l->reply,payload);ADD(c,copy_ns,kvf_now_ns()-t);}}
            else {kvf_reader r={.buffer=l->reply,.size=received};uint32_t n=kvf_get_u32(&r);
                if(!kvf_reader_done(&r)||n>count)st=KVF_PROTOCOL;else if(matched)*matched=n;}
        }
        if(st==KVF_OK)break;
        remote_close(l->socket);l->socket.fd=-1;
        /* The service may expire an idle keepalive before the next send. Retry the
         * immutable request once, within its original budget, never partial GET. */
        if(!reused || (st!=KVF_IO && st!=KVF_PROTOCOL) || kvf_now_ms()>=deadline)break;
        ADD(c,retries,1);
    }
done:
    if(!(c->flags&KVF_CACHE_REUSE_CONNECTION) || st!=KVF_OK){if(l->socket.fd>=0)remote_close(l->socket);l->socket.fd=-1;}
    if(!(c->flags&KVF_CACHE_REUSE_BUFFERS)){free(l->request);free(l->reply);l->request=l->reply=NULL;l->request_capacity=l->reply_capacity=0;}
    pthread_mutex_lock(&c->mutex);l->busy=0;--c->active;pthread_cond_broadcast(&c->changed);pthread_mutex_unlock(&c->mutex);return st;
}
kvf_status kvf_cache_stats_transport(const char *address,kvf_transport transport,
    uint32_t timeout,void *json,size_t capacity,size_t *size) {
    if(!address || !json || !capacity || !size || !timeout ||
       (transport!=KVF_TRANSPORT_TCP && transport!=KVF_TRANSPORT_RDMA_RSOCKET))return KVF_INVALID;
    kvf_endpoint endpoint;
    kvf_status st=kvf_endpoint_parse(address,&endpoint);
    if(st!=KVF_OK || !endpoint.port)return KVF_INVALID;
    uint64_t deadline=kvf_now_ms()+timeout;
    mi_remote_socket socket={.fd=-1};
    st=remote_connect(endpoint,transport,deadline,&socket);
    if(st==KVF_OK)
        st=kvf_socket_rpc(socket,KVF_CACHE_STATS,NULL,json,capacity,size,deadline,NULL);
    remote_close(socket);
    return st;
}
kvf_status kvf_cache_client_stats(kvf_cache_client *c,void *json,size_t capacity,size_t *size) {
    if(!c||!json||!capacity||!size)return KVF_INVALID;
#define V(f) ((unsigned long long)atomic_load_explicit(&c->f,memory_order_relaxed))
    int n=snprintf(json,capacity,"{\"calls\":%llu,\"connections\":%llu,\"allocations\":%llu,\"retries\":%llu,\"pool_ns\":%llu,\"connect_ns\":%llu,\"allocation_ns\":%llu,\"encode_ns\":%llu,\"rpc_ns\":%llu,\"crc_ns\":%llu,\"copy_ns\":%llu}",V(calls),V(connections),V(allocations),V(retries),V(pool_ns),V(connect_ns),V(allocation_ns),V(encode_ns),V(rpc_ns),V(crc_ns),V(copy_ns));
#undef V
    if(n<0||(size_t)n>=capacity)return KVF_LIMIT;
    *size=(size_t)n;return KVF_OK;
}
void kvf_cache_client_destroy(kvf_cache_client *c) {
    if(!c)return;
    pthread_mutex_lock(&c->mutex);c->closing=1;pthread_cond_broadcast(&c->changed);
    while(c->active)pthread_cond_wait(&c->changed,&c->mutex);
    pthread_mutex_unlock(&c->mutex);
    for(unsigned i=0;i<c->lanes;++i){remote_close(c->lane[i].socket);free(c->lane[i].request);free(c->lane[i].reply);}
    pthread_cond_destroy(&c->changed);pthread_mutex_destroy(&c->mutex);free(c);
}
