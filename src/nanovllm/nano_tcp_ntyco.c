/*
 * One NtyCo coroutine owns each peer. The output wake coroutine rearms
 * its fd when the engine queues bytes, without polling for generated tokens.
 */
#include "nty_coroutine.h"
#include "nano_tcp_internal.h"
#include <sys/socket.h>
#include <sys/timerfd.h>

typedef struct {
    TcpServer *server;
    int timer, error;
    bool stopping;
} NtyBackend;

static int watch(int op, int fd, uint32_t interest) {
    struct epoll_event event = {.events = interest, .data.fd = fd};
    return epoll_ctl(nty_coroutine_get_sched()->poller_fd, op, fd, &event);
}

static int await_fd(int fd, uint32_t interest) {
    if (watch(EPOLL_CTL_ADD, fd, interest))
        return -1;
    nty_coroutine *co = nty_coroutine_get_sched()->curr_thread;
    /* NtyCo's wait value 1 only registers the fd. The timer coroutine
     * handles deadlines so there is one scheduler registration per fd. */
    nty_schedule_sched_wait(co, fd, interest & EPOLLOUT ? POLLOUT : POLLIN, 1);
    nty_coroutine_yield(co);
    int result = watch(EPOLL_CTL_DEL, fd, 0);
    nty_schedule_desched_wait(fd);
    return result;
}

static void stop(NtyBackend *backend, int error) {
    if (backend->stopping)
        return;
    backend->stopping = true;
    backend->error = error;
    shutdown(backend->server->listener, SHUT_RDWR);
    nv_tcp_stop_clients(backend->server);
    nv_tcp_wake(backend->server->output_wake);
}

static void refresh_waiters(TcpServer *server) {
    uint64_t now = nv_tcp_now_ms();
    pthread_mutex_lock(&server->lock);
    for (unsigned i = 0; i < CLIENTS; ++i) {
        TcpClient *client = &server->clients[i];
        uint32_t interest = nv_tcp_interest(server, client, now);
        if (!interest || !client->interest || interest == client->interest)
            continue;
        if (watch(EPOLL_CTL_MOD, client->fd, interest))
            nv_tcp_disconnect(server, client);
        else
            client->interest = interest;
    }
    pthread_mutex_unlock(&server->lock);
}

static void peer(void *arg) {
    TcpClient *client = arg;
    TcpServer *server = client->server;
    for (;;) {
        pthread_mutex_lock(&server->lock);
        client->interest = nv_tcp_interest(server, client, nv_tcp_now_ms());
        pthread_mutex_unlock(&server->lock);
        if (!client->interest || await_fd(client->fd, client->interest))
            break;

        /* Another coroutine can have changed the registered interest. */
        struct pollfd fd = {.fd = client->fd, .events = POLLRDHUP};
        if (client->interest & EPOLLIN)
            fd.events |= POLLIN;
        if (client->interest & EPOLLOUT)
            fd.events |= POLLOUT;
        client->interest = 0;
        int result = poll(&fd, 1, 0);
        if (result < 0 && errno != EINTR)
            break;
        if (result <= 0)
            continue;
        uint32_t events = 0;
        if (fd.revents & POLLIN)
            events |= EPOLLIN;
        if (fd.revents & POLLOUT)
            events |= EPOLLOUT;
        if (fd.revents & (POLLRDHUP | POLLERR | POLLHUP | POLLNVAL))
            events |= EPOLLRDHUP;
        nv_tcp_socket_ready(server, 0, client, events);
    }
    pthread_mutex_lock(&server->lock);
    nv_tcp_disconnect(server, client);
    nv_tcp_release_io(client, 1);
    pthread_mutex_unlock(&server->lock);
}

static void listener(void *arg) {
    NtyBackend *backend = arg;
    TcpServer *server = backend->server;
    while (!backend->stopping) {
        if (await_fd(server->listener, EPOLLIN)) {
            stop(backend, errno);
            return;
        }
        if (backend->stopping)
            return;
        int fd = accept4(server->listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == ECONNABORTED)
                continue;
            stop(backend, errno);
            return;
        }
        if (tcp_nodelay(fd)) {
            close(fd);
            continue;
        }
        TcpClient *client = nv_tcp_accept(server, fd);
        if (!client)
            continue;
        pthread_mutex_lock(&server->lock);
        client->pending = 1;
        pthread_mutex_unlock(&server->lock);
        nty_coroutine *coroutine;
        if (nty_coroutine_create(&coroutine, peer, client)) {
            pthread_mutex_lock(&server->lock);
            nv_tcp_disconnect(server, client);
            nv_tcp_release_io(client, 1);
            pthread_mutex_unlock(&server->lock);
        }
    }
}

static void writer_wake(void *arg) {
    NtyBackend *backend = arg;
    while (!backend->stopping) {
        if (await_fd(backend->server->output_wake, EPOLLIN)) {
            stop(backend, errno);
            return;
        }
        nv_tcp_drain(backend->server->output_wake);
        refresh_waiters(backend->server);
    }
}

static void timer(void *arg) {
    NtyBackend *backend = arg;
    while (!backend->stopping) {
        if (await_fd(backend->timer, EPOLLIN)) {
            stop(backend, errno);
            return;
        }
        if (nv_tcp_stopping(backend->server)) {
            stop(backend, 0);
            return;
        }
        uint64_t ticks;
        ssize_t size = read(backend->timer, &ticks, sizeof(ticks));
        if (size < 0 && (errno == EINTR || errno == EAGAIN))
            continue;
        if (size != sizeof(ticks)) {
            stop(backend, size < 0 ? errno : EIO);
            return;
        }
        refresh_waiters(backend->server);
    }
}

int nv_tcp_ntyco_run(TcpServer *server) {
    int timer_fd = timerfd_create(CLOCK_MONOTONIC, TFD_NONBLOCK | TFD_CLOEXEC);
    if (timer_fd < 0)
        return -1;
    struct itimerspec interval = {
        .it_value = {.tv_nsec = TCP_WAIT_MS * 1000000L},
        .it_interval = {.tv_nsec = TCP_WAIT_MS * 1000000L}
    };
    if (timerfd_settime(timer_fd, 0, &interval, NULL)) {
        int error = errno;
        close(timer_fd);
        errno = error;
        return -1;
    }

    NtyBackend backend = {.server = server, .timer = timer_fd};
    nty_coroutine *coroutine;
    if (nty_coroutine_create(&coroutine, timer, &backend) ||
        nty_coroutine_create(&coroutine, writer_wake, &backend) ||
        nty_coroutine_create(&coroutine, listener, &backend))
        stop(&backend, ENOMEM);
    else if (nv_tcp_ready(server))
        stop(&backend, errno ? errno : EIO);
    nty_schedule_run();
    close(timer_fd);
    if (!backend.error)
        return 0;
    errno = backend.error;
    return -1;
}
