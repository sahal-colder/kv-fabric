/*
 * io_uring owns at most one receive/disconnect watch and one send per peer.
 * Userdata is stable until both completions arrive, including on shutdown.
 */
#define _GNU_SOURCE
#include "nano_tcp_internal.h"
#include "../network/tcp_uring.h"
#include <poll.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

enum { ACCEPT = 1, WAKE, FIRST_CLIENT };
enum { RECEIVE, DISCONNECT, SEND, CLIENT_TAGS };
enum { RX_PENDING = 1, TX_PENDING = 2 };

typedef struct {
    struct io_uring ring;
    unsigned pending;
    bool accepting, watching;
} Proactor;

static struct io_uring_sqe *operation(Proactor *io) {
    struct io_uring_sqe *sqe = io_uring_get_sqe(&io->ring);
    if (sqe)
        ++io->pending;
    return sqe;
}

static int queue_io(TcpServer *server, Proactor *io) {
    if (!io->accepting) {
        struct io_uring_sqe *sqe = operation(io);
        if (!sqe)
            return -ENOSPC;
        io_uring_prep_accept(sqe, server->listener, NULL, NULL, SOCK_CLOEXEC);
        sqe->user_data = ACCEPT;
        io->accepting = true;
    }
    if (!io->watching) {
        struct io_uring_sqe *sqe = operation(io);
        if (!sqe)
            return -ENOSPC;
        io_uring_prep_poll_add(sqe, server->output_wake, POLLIN);
        sqe->user_data = WAKE;
        io->watching = true;
    }

    int result = 0;
    uint64_t now = nv_tcp_now_ms();
    pthread_mutex_lock(&server->lock);
    for (unsigned i = 0; i < CLIENTS; ++i) {
        TcpClient *client = &server->clients[i];
        uint32_t interest = nv_tcp_interest(server, client, now);
        if (!interest)
            continue;
        uint64_t tag = FIRST_CLIENT + i * CLIENT_TAGS;
        if (!(client->pending & RX_PENDING)) {
            struct io_uring_sqe *sqe = operation(io);
            if (!sqe) {
                result = -ENOSPC;
                break;
            }
            if (interest & EPOLLIN) {
                void *buffer;
                size_t size = nv_tcp_input(client, &buffer);
                io_uring_prep_recv(sqe, client->fd, buffer, size, 0);
            } else {
                io_uring_prep_poll_add(sqe, client->fd, POLLRDHUP | POLLHUP | POLLERR);
            }
            sqe->user_data = tag + (interest & EPOLLIN ? RECEIVE : DISCONNECT);
            client->pending |= RX_PENDING;
        }
        if ((interest & EPOLLOUT) && !(client->pending & TX_PENDING)) {
            struct io_uring_sqe *sqe = operation(io);
            if (!sqe) {
                result = -ENOSPC;
                break;
            }
            const void *buffer;
            size_t size = nv_tcp_output(client, &buffer);
            io_uring_prep_send(sqe, client->fd, buffer, size, MSG_NOSIGNAL);
            sqe->user_data = tag + SEND;
            client->pending |= TX_PENDING;
        }
    }
    pthread_mutex_unlock(&server->lock);
    return result;
}

static bool retryable(int result) {
    return result == -EINTR || result == -EAGAIN || result == -ECONNABORTED;
}

static int complete(TcpServer *server, Proactor *io, struct io_uring_cqe *cqe, bool stopping) {
    uint64_t data = cqe->user_data;
    int result = cqe->res;
    io_uring_cqe_seen(&io->ring, cqe);
    --io->pending;

    if (data == ACCEPT) {
        io->accepting = false;
        if (result >= 0) {
            if (stopping || tcp_nodelay(result))
                close(result);
            else
                nv_tcp_accept(server, result);
        }
        return !stopping && result < 0 && !retryable(result) ? result : 0;
    }
    if (data == WAKE) {
        io->watching = false;
        if (!stopping)
            nv_tcp_drain(server->output_wake);
        return !stopping && result < 0 && !retryable(result) ? result : 0;
    }

    unsigned tag = (unsigned)(data - FIRST_CLIENT);
    TcpClient *client = &server->clients[tag / CLIENT_TAGS];
    unsigned kind = tag % CLIENT_TAGS;
    pthread_mutex_lock(&server->lock);
    nv_tcp_release_io(client, kind == SEND ? TX_PENDING : RX_PENDING);
    if (client->open) {
        if (kind == RECEIVE)
            nv_tcp_received(server, client, result);
        else if (kind == SEND)
            nv_tcp_sent(server, client, result);
        else if (!retryable(result))
            nv_tcp_disconnect(server, client);
    }
    pthread_mutex_unlock(&server->lock);
    return 0;
}

/* A broken ring can no longer prove that the kernel stopped using buffers. */
static void ring_failure(int status) {
    fprintf(stderr, "TCP io_uring ring failure: %s\n", strerror(-status));
    _Exit(EXIT_FAILURE);
}

int nv_tcp_proactor_run(TcpServer *server) {
    Proactor io = {0};
    int result = io_uring_queue_init(2 * CLIENTS + 2, &io.ring, 0);
    if (result < 0) {
        errno = -result;
        return -1;
    }
    result = nv_tcp_ready(server) ? -(errno ? errno : EIO) : 0;
    while (!result && !nv_tcp_stopping(server)) {
        result = queue_io(server, &io);
        if (result)
            break;
        int status = tcp_uring_submit(&io.ring);
        if (status < 0)
            ring_failure(status);

        struct __kernel_timespec timeout = {.tv_nsec = TCP_WAIT_MS * 1000000L};
        struct io_uring_cqe *cqe;
        status = io_uring_wait_cqe_timeout(&io.ring, &cqe, &timeout);
        if (status == -ETIMEDOUT || status == -ETIME || status == -EINTR)
            continue;
        if (status < 0)
            ring_failure(status);
        do {
            result = complete(server, &io, cqe, false);
            if (result)
                break;
            status = io_uring_peek_cqe(&io.ring, &cqe);
            if (status < 0 && status != -EAGAIN)
                ring_failure(status);
        } while (!status);
    }

    shutdown(server->listener, SHUT_RDWR);
    nv_tcp_stop_clients(server);
    nv_tcp_wake(server->output_wake);
    int status = tcp_uring_submit(&io.ring);
    if (status < 0)
        ring_failure(status);
    while (io.pending) {
        struct io_uring_cqe *cqe;
        status = io_uring_wait_cqe(&io.ring, &cqe);
        if (status == -EINTR)
            continue;
        if (status < 0)
            ring_failure(status);
        complete(server, &io, cqe, true);
    }
    io_uring_queue_exit(&io.ring);
    if (!result)
        return 0;
    errno = -result;
    return -1;
}
