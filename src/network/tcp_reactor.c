#define _GNU_SOURCE
#include "tcp_reactor.h"
#include <errno.h>
#include <netinet/tcp.h>
#include <stddef.h>
#include <sys/socket.h>
#include <unistd.h>

int tcp_listener_open(const struct sockaddr_in *address, int backlog, int flags) {
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | flags, 0);
    if (fd < 0)
        return -1;
    int reuse = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse)) == 0 &&
        bind(fd, (const struct sockaddr *)address, sizeof(*address)) == 0 && listen(fd, backlog) == 0)
        return fd;
    int error = errno;
    close(fd);
    errno = error;
    return -1;
}

int tcp_nodelay(int fd) {
    int enabled = 1;
    return setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &enabled, sizeof(enabled));
}

int tcp_reactor_watch(int poller, int op, int fd, void *client, uint32_t events) {
    struct epoll_event event = {.events = events, .data.ptr = client};
    return epoll_ctl(poller, op, fd, &event);
}

int tcp_reactor_run(int listener, int wake, const tcp_reactor_hooks *hooks, void *context) {
    int poller = epoll_create1(EPOLL_CLOEXEC);
    if (poller < 0)
        return -1;
    int result = -1, error;
    if (tcp_reactor_watch(poller, EPOLL_CTL_ADD, listener, NULL, EPOLLIN) ||
        (wake >= 0 && tcp_reactor_watch(poller, EPOLL_CTL_ADD, wake, &wake, EPOLLIN)))
        goto done;
    if (hooks->started && hooks->started(context))
        goto done;

    while (!hooks->stopping(context)) {
        struct epoll_event events[128];
        int ready = epoll_wait(poller, events, 128, 250);
        if (ready < 0 && errno == EINTR)
            continue;
        if (ready < 0)
            goto done;
        for (int i = 0; i < ready; ++i) {
            void *client = events[i].data.ptr;
            if (client == &wake)
                continue;
            if (client) {
                if (hooks->ready(context, poller, client, events[i].events))
                    goto done;
                continue;
            }
            int fd = accept4(listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
            if (fd < 0) {
                if (errno == EAGAIN || errno == EINTR || errno == ECONNABORTED)
                    continue;
                goto done;
            }
            if (tcp_nodelay(fd))
                close(fd);
            else
                hooks->accepted(context, poller, fd);
        }
        /* Apply worker notifications after every socket event in this batch. */
        if (hooks->tick)
            hooks->tick(context, poller);
    }
    result = 0;
done:
    error = errno;
    close(poller);
    errno = error;
    return result;
}
