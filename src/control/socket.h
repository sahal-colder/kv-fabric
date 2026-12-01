#ifndef KVF_SOCKET_H
#define KVF_SOCKET_H

#include "kvfabric/wire.h"
#include <poll.h>

/* An rsocket descriptor is only valid with the corresponding r* calls. */
typedef struct {
    int fd;
    kvf_transport transport;
} mi_remote_socket;

unsigned remote_rdma_pending_closes(void);
const char *remote_rdma_unavailable(void);
kvf_status remote_listen(kvf_endpoint *endpoint, unsigned lanes, kvf_transport transport,
                          mi_remote_socket *out);
mi_remote_socket remote_accept(mi_remote_socket listener);
kvf_status remote_connect(kvf_endpoint endpoint, kvf_transport transport, uint64_t deadline,
                           mi_remote_socket *out);
int remote_poll(kvf_transport transport, struct pollfd *fds, nfds_t count, int tcp_timeout_ms);
kvf_status remote_wait(mi_remote_socket socket, short events, uint64_t deadline);
void remote_close(mi_remote_socket socket);

kvf_status kvf_socket_send_frame(mi_remote_socket socket, kvf_frame frame, const void *payload,
                                 uint64_t deadline);
kvf_status kvf_socket_recv_frame(mi_remote_socket socket, kvf_frame *frame, void *payload,
                                 size_t capacity, uint64_t deadline, kvf_receive_timing *timing);
kvf_status kvf_socket_rpc(mi_remote_socket socket, kvf_opcode opcode, const kvf_writer *request,
                          void *reply, size_t capacity, size_t *reply_size, uint64_t deadline,
                          kvf_receive_timing *timing);
typedef void (*kvf_socket_connection_fn)(void *context, unsigned lane, mi_remote_socket socket,
                                         uint64_t deadline);
kvf_status kvf_socket_server_start(kvf_endpoint endpoint, kvf_transport transport, unsigned lanes,
                                   uint32_t timeout, kvf_socket_connection_fn handle, void *context,
                                   kvf_server **out);

#endif
