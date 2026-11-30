/* Single owning SPDK thread; callers borrow ranges until wait returns. */
#ifndef MINIINFER_SPDK_BRIDGE_H
#define MINIINFER_SPDK_BRIDGE_H
#include "miniinfer/storage_backend.h"
#include "io_transfer.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef struct mi_spdk_device mi_spdk_device;
typedef struct mi_spdk_request mi_spdk_request;
typedef struct mi_spdk_stats {
    uint64_t submitted, completed, requests, finished, queue_waits, pool_waits, copy_ns;
    unsigned inflight, max_inflight, active_requests, max_active_requests;
} mi_spdk_stats;
mi_status mi_spdk_open(mi_spdk_config config, mi_spdk_device **out);
mi_status mi_spdk_open_ex(mi_spdk_config config, mi_spdk_options options, mi_spdk_device **out);
/* Nonblocking pool acquisition: EBUSY means no request/DMA slot is free.
 * Overlapping writes (including sectors touched by legacy RMW) need caller exclusion. */
mi_status mi_spdk_submit(mi_spdk_device *device, int write, mi_io_range range, mi_spdk_request **out);
/* wait consumes the request; exactly one waiter. cancel does not consume it.
 * Cancellation returns EBUSY after current DMA completes; prior writes may persist. */
mi_status mi_spdk_submit_notify(mi_spdk_device *,int,mi_io_range,mi_io_notify_fn,void *,mi_spdk_request **);
mi_status mi_spdk_wait(mi_spdk_request *request);
mi_status mi_spdk_wait_metrics(mi_spdk_request *request, mi_io_metrics *metrics);
void mi_spdk_cancel(mi_spdk_request *request);
mi_status mi_spdk_transfer(mi_spdk_device *device, int write, mi_io_range range);
mi_status mi_spdk_transfer_batch(mi_spdk_device *device, int write, const mi_io_range *ranges,
                                 size_t count, mi_status *results);
void mi_spdk_get_stats(mi_spdk_device *device, mi_spdk_stats *out);
/* Caller stops producers and consumes all write tickets before this barrier.
 * Requires a bdev with real FLUSH support (NVMe enable_flush=true). */
mi_status mi_spdk_flush(mi_spdk_device *device);
/* A whole aligned single-chunk read may retain the request's DMA allocation.
 * wait_buffer waits for NVMe completion without consuming the ticket. The caller
 * must finish CRC and all CUDA DMA (Event completion) BEFORE mi_spdk_wait releases
 * the slot. Close intentionally waits for outstanding borrowed tickets. */
mi_status mi_spdk_submit_read_buffer(mi_spdk_device *, uint64_t offset, size_t bytes,
                                    mi_spdk_request **out);
mi_status mi_spdk_wait_buffer(mi_spdk_request *, void **data);
/* Idle-device setup only. Registration is owned by the caller and must be undone
 * after all GPU events, before close. Returns the number of stable DMA addresses. */
unsigned mi_spdk_dma_buffers(mi_spdk_device *, void **buffers, unsigned capacity, size_t *bytes);
/* Stop producers before close. Accepted requests must still be waited by their owners.
 * Shutdown drains callbacks; it never frees DMA on an elapsed timeout. */
void mi_spdk_close(mi_spdk_device *device);
#ifdef __cplusplus
}
#endif
#endif
