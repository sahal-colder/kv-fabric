/*
 * 存储层的对齐文件记录 I/O。后端拥有 fd，本模块拥有注册的 Segment 和 Ring。
 * 调用方必须持有效的槽引用，不得持元数据锁跨过 I/O 或 DMA。
 */
#ifndef MINIINFER_DIRECT_IO_H
#define MINIINFER_DIRECT_IO_H

#include "miniinfer/storage_backend.h"
#include "io_transfer.h"

typedef struct mi_direct_io mi_direct_io;
enum { MI_DIRECT_HEADER_BYTES = 4096 };

mi_status mi_direct_create(int fd, int device, size_t stride, unsigned depth, mi_direct_io **out);
mi_status mi_direct_create_ex(int fd, int device, size_t stride, unsigned depth,
                               unsigned io_cpu_plus_one, mi_direct_io **out);
void mi_direct_destroy(mi_direct_io *io);
/* Hard I/O errors fence allocation/transfer until the backend is reopened. */
int mi_direct_failed(const mi_direct_io *io);
int mi_direct_gpu_pending(const mi_direct_io *io);
void mi_direct_get_metrics(mi_direct_io *io, mi_storage_metrics *out);
const char *mi_direct_mode(const mi_direct_io *io);
mi_status mi_direct_record(mi_direct_io *io, int write, uint64_t offset,
                            const mi_block_meta *meta, void *data, int device, mi_ssd_verify verify);

#ifdef MINIINFER_WITH_URING
mi_status mi_direct_submit_notify(mi_direct_io *,int,mi_io_range,mi_io_notify_fn,void *,mi_uring_request **);
mi_status mi_direct_finish(mi_direct_io *,mi_uring_request *,mi_io_metrics *);
#endif
#endif
