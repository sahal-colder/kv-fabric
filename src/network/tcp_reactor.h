#ifndef TCP_REACTOR_H
#define TCP_REACTOR_H

#include <netinet/in.h>
#include <sys/epoll.h>

typedef struct {
    int (*stopping)(void *context);
    int (*started)(void *context);
    /* The callback owns the accepted descriptor. */
    void (*accepted)(void *context, int poller, int fd);
    int (*ready)(void *context, int poller, void *client, uint32_t events);
    void (*tick)(void *context, int poller);
} tcp_reactor_hooks;

int tcp_listener_open(const struct sockaddr_in *address, int backlog, int flags);
int tcp_nodelay(int fd);
int tcp_reactor_watch(int poller, int op, int fd, void *client, uint32_t events);
/* Listener and optional wake descriptor are borrowed. The tick drains the wake descriptor. */
int tcp_reactor_run(int listener, int wake, const tcp_reactor_hooks *hooks, void *context);

#endif
