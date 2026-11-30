/*
 * The network backend owns sockets. One engine thread owns inference and cache state.
 * The mutex protects the request queue, slot lifetime and bounded output buffers.
 */
#define _GNU_SOURCE
#include "nano_tcp_internal.h"
#include "nano_cache.h"
#include <arpa/inet.h>
#include <errno.h>
#include <inttypes.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

enum { PROMPT = 1, DELTA, DONE, ERROR };
static const char *const backend_names[] = {
    [NV_TCP_REACTOR] = "reactor", [NV_TCP_PROACTOR] = "proactor", [NV_TCP_NTYCO] = "ntyco"
};

static atomic_bool stop_requested;

static void stop_signal(int signum) {
    (void)signum;
    atomic_store_explicit(&stop_requested, true, memory_order_relaxed);
}

int nv_tcp_stopping(void *context) {
    (void)context;
    return atomic_load_explicit(&stop_requested, memory_order_relaxed);
}

uint64_t nv_tcp_now_ms(void) {
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (uint64_t)time.tv_sec * 1000 + (uint64_t)time.tv_nsec / 1000000;
}

void nv_tcp_wake(int fd) {
    while (eventfd_write(fd, 1) < 0 && errno == EINTR)
        ;
}

void nv_tcp_drain(int fd) {
    eventfd_t counter;
    while (eventfd_read(fd, &counter) < 0 && errno == EINTR)
        ;
}

/* Outstanding sends keep their bytes occupied until the network backend
 * reports completion. Appending only writes to the free part of the ring. */
static void append_bytes(TcpClient *client, const void *data, size_t size) {
    size_t end = (client->output_start + client->output_size) % OUTPUT_BYTES;
    size_t first = size < OUTPUT_BYTES - end ? size : OUTPUT_BYTES - end;
    memcpy(client->output + end, data, first);
    if (first < size)
        memcpy(client->output, (const unsigned char *)data + first, size - first);
    client->output_size += size;
}

static bool append_frame(TcpClient *client, unsigned char type, const char *data, size_t size) {
    unsigned char frame[5];
    if (size + sizeof(frame) > OUTPUT_BYTES - client->output_size)
        return false;
    uint32_t length = htonl((uint32_t)size + 1);
    memcpy(frame, &length, sizeof(length));
    frame[4] = type;
    append_bytes(client, frame, sizeof(frame));
    if (size)
        append_bytes(client, data, size);
    return true;
}

static void unqueue(TcpServer *server, TcpClient *client) {
    TcpClient **link = &server->head;
    while (*link != client)
        link = &(*link)->next;
    *link = client->next;
    if (!*link)
        server->tail = link;
}

static void close_fd(TcpClient *client) {
    close(client->fd);
    client->fd = -1;
}

void nv_tcp_release_io(TcpClient *client, unsigned operation) {
    client->pending &= ~operation;
    if (!client->open && !client->pending)
        close_fd(client);
}

/* The engine reclaims running slots, and the network retains descriptors
 * until every pending operation or coroutine has returned. */
void nv_tcp_disconnect(TcpServer *server, TcpClient *client) {
    if (!client->open)
        return;
    client->open = false;
    if (client->pending)
        shutdown(client->fd, SHUT_RDWR);
    else
        close_fd(client);
    if (client->state == RUNNING) {
        nv_tcp_wake(server->cancel_wake);
        return;
    }
    if (client->state == QUEUED)
        unqueue(server, client);
    client->state = FREE;
}

static void reject(TcpClient *client, const char *reason) {
    client->overflow = !append_frame(client, ERROR, reason, strlen(reason));
    client->state = FINISHED;
    client->deadline = 0;
}

size_t nv_tcp_input(TcpClient *client, void **buffer) {
    *buffer = client->prompt_bytes ? (void *)(client->prompt + client->received)
                                   : client->header + client->received;
    return (client->prompt_bytes ? client->prompt_bytes : sizeof(client->header)) - client->received;
}

void nv_tcp_received(TcpServer *server, TcpClient *client, ssize_t count) {
    if (count == -EINTR || count == -EAGAIN || count == -EWOULDBLOCK)
        return;
    if (count <= 0) {
        nv_tcp_disconnect(server, client);
        return;
    }
    client->received += (size_t)count;
    if (!client->prompt_bytes) {
        if (client->received != sizeof(client->header))
            return;
        uint32_t length;
        memcpy(&length, client->header, sizeof(length));
        length = ntohl(length);
        if (client->header[4] != PROMPT || length <= 1 || length > PROMPT_BYTES + 1) {
            reject(client, "expected one PROMPT frame of 1 to 65536 bytes");
            return;
        }
        client->prompt_bytes = length - 1;
        client->received = 0;
        return;
    }
    if (client->received != client->prompt_bytes)
        return;
    if (memchr(client->prompt, '\0', client->prompt_bytes)) {
        reject(client, "prompt contains NUL");
        return;
    }
    client->prompt[client->prompt_bytes] = '\0';
    client->state = QUEUED;
    client->deadline = 0;
    client->next = NULL;
    *server->tail = client;
    server->tail = &client->next;
    pthread_cond_signal(&server->queued);
}

TcpClient *nv_tcp_accept(TcpServer *server, int fd) {
    pthread_mutex_lock(&server->lock);
    for (unsigned i = 0; i < CLIENTS; ++i) {
        TcpClient *client = &server->clients[i];
        if (client->state != FREE || client->pending)
            continue;
        client->server = server;
        client->open = true;
        client->fd = fd;
        client->state = INPUT;
        client->overflow = false;
        client->interest = 0;
        client->deadline = nv_tcp_now_ms() + IO_TIMEOUT_MS;
        client->received = client->prompt_bytes = client->output_start = client->output_size = 0;
        pthread_mutex_unlock(&server->lock);
        return client;
    }
    pthread_mutex_unlock(&server->lock);
    close(fd);
    return NULL;
}

size_t nv_tcp_output(const TcpClient *client, const void **buffer) {
    *buffer = client->output + client->output_start;
    size_t contiguous = OUTPUT_BYTES - client->output_start;
    return client->output_size < contiguous ? client->output_size : contiguous;
}

void nv_tcp_sent(TcpServer *server, TcpClient *client, ssize_t count) {
    if (count > 0) {
        client->output_start = (client->output_start + (size_t)count) % OUTPUT_BYTES;
        client->output_size -= (size_t)count;
        client->deadline = nv_tcp_now_ms() + IO_TIMEOUT_MS;
    } else if (count != -EINTR && count != -EAGAIN && count != -EWOULDBLOCK) {
        nv_tcp_disconnect(server, client);
    }
}

int nv_tcp_socket_ready(void *context, int poller, void *connection, uint32_t events) {
    (void)poller;
    TcpServer *server = context;
    TcpClient *client = connection;
    pthread_mutex_lock(&server->lock);
    if (events & (EPOLLERR | EPOLLHUP | EPOLLRDHUP)) {
        nv_tcp_disconnect(server, client);
    } else if ((events & EPOLLIN) && client->state == INPUT) {
        void *buffer;
        size_t size = nv_tcp_input(client, &buffer);
        ssize_t count = recv(client->fd, buffer, size, 0);
        nv_tcp_received(server, client, count < 0 ? -errno : count);
    } else if ((events & EPOLLOUT) && client->output_size) {
        const void *buffer;
        size_t size = nv_tcp_output(client, &buffer);
        ssize_t count = send(client->fd, buffer, size, MSG_NOSIGNAL);
        nv_tcp_sent(server, client, count < 0 ? -errno : count);
    }
    pthread_mutex_unlock(&server->lock);
    return 0;
}

uint32_t nv_tcp_interest(TcpServer *server, TcpClient *client, uint64_t now) {
    if (!client->open)
        return 0;
    if (client->overflow || (client->state == FINISHED && !client->output_size) ||
        (client->deadline && now >= client->deadline)) {
        nv_tcp_disconnect(server, client);
        return 0;
    }
    if (client->state == INPUT)
        return EPOLLRDHUP | EPOLLIN;
    if (!client->output_size) {
        client->deadline = 0;
        return EPOLLRDHUP;
    }
    if (!client->deadline)
        client->deadline = now + IO_TIMEOUT_MS;
    return EPOLLRDHUP | EPOLLOUT;
}

static void reactor_accepted(void *context, int poller, int fd) {
    TcpServer *server = context;
    TcpClient *client = nv_tcp_accept(server, fd);
    if (!client)
        return;
    pthread_mutex_lock(&server->lock);
    client->interest = EPOLLRDHUP | EPOLLIN;
    if (tcp_reactor_watch(poller, EPOLL_CTL_ADD, fd, client, client->interest))
        nv_tcp_disconnect(server, client);
    pthread_mutex_unlock(&server->lock);
}

static void reactor_tick(void *context, int poller) {
    TcpServer *server = context;
    nv_tcp_drain(server->output_wake);
    uint64_t now = nv_tcp_now_ms();
    pthread_mutex_lock(&server->lock);
    for (unsigned i = 0; i < CLIENTS; ++i) {
        TcpClient *client = &server->clients[i];
        uint32_t interest = nv_tcp_interest(server, client, now);
        if (interest && interest != client->interest) {
            if (tcp_reactor_watch(poller, EPOLL_CTL_MOD, client->fd, client, interest))
                nv_tcp_disconnect(server, client);
            else
                client->interest = interest;
        }
    }
    pthread_mutex_unlock(&server->lock);
}

static bool connected(TcpServer *server, TcpClient *client) {
    pthread_mutex_lock(&server->lock);
    bool open = client->open;
    pthread_mutex_unlock(&server->lock);
    return open;
}

static bool emit(TcpServer *server, TcpClient *client, const char *text) {
    if (!*text)
        return true;
    pthread_mutex_lock(&server->lock);
    bool ok = client->open && append_frame(client, DELTA, text, strlen(text));
    client->overflow = !ok;
    pthread_mutex_unlock(&server->lock);
    nv_tcp_wake(server->output_wake);
    return ok;
}

static void infer(TcpServer *server, TcpClient *client) {
    NvEngine *engine = server->engine;
    uint64_t reused = engine->cache.hits, prefilled = engine->prefill_tokens;
#ifdef NANO_WITH_REMOTE_KV
    NvRemoteStats before;
    if (server->trace)
        nv_engine_remote_stats(engine, &before);
#endif
    int length, id = -1;
    bool open = connected(server, client);
    if (open) {
        int *tokens = nv_encode(server->tokenizer, client->prompt, &length);
        id = nv_engine_add(engine, tokens, length, server->max_new, server->sampling);
        free(tokens);
    }
    if (id >= 0) {
        NvSequence *seq = engine->requests[id];
        int emitted = seq->prompt_len;
        while (nv_engine_has_work(engine) && (open = connected(server, client))) {
            if (!nv_engine_step(engine)) {
                nv_engine_wait_interruptible(engine, server->cancel_wake);
                continue;
            }
            while (emitted < seq->num_tokens) {
                int token = seq->tokens[emitted++];
                if (token != 1 && token != 2 &&
                    !emit(server, client, nv_decode(server->tokenizer, seq->tokens[emitted - 2], token))) {
                    open = false;
                    break;
                }
            }
            if (!open)
                break;
        }
        if (!open)
            nv_engine_cancel(engine, id);
        nv_engine_clear_requests(engine);
    }

    if (server->trace) {
        uint64_t remote = 0;
#ifdef NANO_WITH_REMOTE_KV
        NvRemoteStats after;
        nv_engine_remote_stats(engine, &after);
        remote = after.remote_prefill_skipped_tokens - before.remote_prefill_skipped_tokens;
#endif
        fprintf(stderr, "tcp_request=%s reused=%" PRIu64 " prefilled=%" PRIu64
                        " remote_prefill_skipped_tokens=%" PRIu64 "\n",
                !open ? "cancelled" : id < 0 ? "rejected" : "done", engine->cache.hits - reused,
                engine->prefill_tokens - prefilled, remote);
    }

    pthread_mutex_lock(&server->lock);
    if (client->open) {
        if (!client->overflow && id < 0)
            reject(client, "request exceeds model context or KV pool capacity");
        else if (!client->overflow)
            client->overflow = !append_frame(client, DONE, NULL, 0);
        client->state = FINISHED;
    } else {
        client->state = FREE;
    }
    pthread_mutex_unlock(&server->lock);
    nv_tcp_wake(server->output_wake);
}

static void *engine_main(void *context) {
    TcpServer *server = context;
    pthread_mutex_lock(&server->lock);
    for (;;) {
        while (!server->stop && !server->head)
            pthread_cond_wait(&server->queued, &server->lock);
        if (server->stop)
            break;
        TcpClient *client = server->head;
        unqueue(server, client);
        client->state = RUNNING;
        nv_tcp_drain(server->cancel_wake);
        pthread_mutex_unlock(&server->lock);
        infer(server, client);
        pthread_mutex_lock(&server->lock);
    }
    pthread_mutex_unlock(&server->lock);
    return NULL;
}

static int listen_on(const char *endpoint, NvTcpBackend backend) {
    struct sockaddr_in address = {.sin_family = AF_INET};
    const char *colon = strchr(endpoint, ':');
    char ip[INET_ADDRSTRLEN];
    if (!colon || colon == endpoint || (size_t)(colon - endpoint) >= sizeof(ip) ||
        colon[1] < '0' || colon[1] > '9')
        goto invalid;
    memcpy(ip, endpoint, (size_t)(colon - endpoint));
    ip[colon - endpoint] = '\0';
    char *end;
    unsigned long port = strtoul(colon + 1, &end, 10);
    if (*end || port > UINT16_MAX || inet_pton(AF_INET, ip, &address.sin_addr) != 1)
        goto invalid;
    address.sin_port = htons((uint16_t)port);
    return tcp_listener_open(&address, CLIENTS, backend == NV_TCP_PROACTOR ? 0 : SOCK_NONBLOCK);
invalid:
    errno = EINVAL;
    return -1;
}

int nv_tcp_parse_backend(const char *name, NvTcpBackend *out) {
    for (unsigned i = 0; i < sizeof(backend_names) / sizeof(*backend_names); ++i) {
        if (strcmp(name, backend_names[i]) == 0) {
            *out = (NvTcpBackend)i;
#ifndef NANO_WITH_TCP_PROACTOR
            if (*out == NV_TCP_PROACTOR)
                return -2;
#endif
            return 0;
        }
    }
    return -1;
}

int nv_tcp_ready(void *context) {
    TcpServer *server = context;
    struct sockaddr_in address;
    socklen_t addr_size = sizeof(address);
    char ip[INET_ADDRSTRLEN];
    if (getsockname(server->listener, (struct sockaddr *)&address, &addr_size) ||
        !inet_ntop(AF_INET, &address.sin_addr, ip, sizeof(ip)))
        return -1;
    fprintf(stderr, "tcp_backend=%s\n", backend_names[server->backend]);
    return printf("READY %s:%u\n", ip, (unsigned)ntohs(address.sin_port)) < 0 || fflush(stdout) ? -1 : 0;
}

void nv_tcp_stop_clients(TcpServer *server) {
    pthread_mutex_lock(&server->lock);
    server->stop = true;
    for (unsigned i = 0; i < CLIENTS; ++i)
        nv_tcp_disconnect(server, &server->clients[i]);
    pthread_cond_signal(&server->queued);
    pthread_mutex_unlock(&server->lock);
}

static int run_backend(TcpServer *server) {
#ifdef NANO_WITH_TCP_PROACTOR
    if (server->backend == NV_TCP_PROACTOR)
        return nv_tcp_proactor_run(server);
#endif
    if (server->backend == NV_TCP_NTYCO)
        return nv_tcp_ntyco_run(server);
    const tcp_reactor_hooks hooks = {.stopping = nv_tcp_stopping, .started = nv_tcp_ready,
        .accepted = reactor_accepted, .ready = nv_tcp_socket_ready, .tick = reactor_tick};
    return tcp_reactor_run(server->listener, server->output_wake, &hooks, server);
}

int nv_tcp_serve(NvEngine *engine, const NvTokenizer *tokenizer, const char *endpoint,
                 NvTcpBackend backend, int max_new, NvSampling sampling, int trace) {
    int listener = listen_on(endpoint, backend);
    if (listener < 0) {
        perror("TCP listen");
        return -1;
    }
    TcpServer *server = nv_alloc(1, sizeof(*server));
    server->tail = &server->head;
    server->listener = listener;
    server->backend = backend;
    server->engine = engine;
    server->tokenizer = tokenizer;
    server->max_new = max_new;
    server->sampling = sampling;
    server->trace = trace;
    server->output_wake = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    server->cancel_wake = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    int result = -1;
    if (server->output_wake < 0 || server->cancel_wake < 0) {
        perror("TCP setup");
        goto done;
    }

    atomic_store_explicit(&stop_requested, false, memory_order_relaxed);
    struct sigaction action = {.sa_handler = stop_signal}, previous_int, previous_term;
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGINT, &action, &previous_int))
        goto signals_failed;
    if (sigaction(SIGTERM, &action, &previous_term))
        goto restore_int;

    int error = pthread_mutex_init(&server->lock, NULL);
    if (error)
        goto restore_signals;
    error = pthread_cond_init(&server->queued, NULL);
    if (error)
        goto destroy_mutex;
    pthread_t thread;
    error = pthread_create(&thread, NULL, engine_main, server);
    if (error)
        goto destroy_cond;

    result = run_backend(server);
    if (result)
        perror(backend_names[backend]);
    nv_tcp_stop_clients(server);
    pthread_join(thread, NULL);

destroy_cond:
    pthread_cond_destroy(&server->queued);
destroy_mutex:
    pthread_mutex_destroy(&server->lock);
restore_signals:
    if (error)
        fprintf(stderr, "TCP thread setup: %s\n", strerror(error));
    sigaction(SIGTERM, &previous_term, NULL);
    sigaction(SIGINT, &previous_int, NULL);
    goto done;
restore_int:
    sigaction(SIGINT, &previous_int, NULL);
signals_failed:
    fputs("TCP signal setup failed\n", stderr);
done:
    if (server->output_wake >= 0)
        close(server->output_wake);
    if (server->cancel_wake >= 0)
        close(server->cancel_wake);
    close(listener);
    free(server);
    return result;
}
