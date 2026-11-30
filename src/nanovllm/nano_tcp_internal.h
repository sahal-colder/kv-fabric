#ifndef NANO_TCP_INTERNAL_H
#define NANO_TCP_INTERNAL_H

#include "nano_tcp.h"
#include "../network/tcp_reactor.h"
#include <pthread.h>
#include <stdbool.h>
#include <sys/types.h>

enum { CLIENTS = 32, PROMPT_BYTES = 64 * 1024, OUTPUT_BYTES = 64 * 1024, IO_TIMEOUT_MS = 15000 };
enum { TCP_WAIT_MS = 250 };
typedef enum { FREE, INPUT, QUEUED, RUNNING, FINISHED } TcpState;

typedef struct TcpServer TcpServer;
typedef struct TcpClient {
    TcpServer *server;
    struct TcpClient *next;
    TcpState state;
    bool open, overflow;
    int fd;
    unsigned pending;
    uint32_t interest;
    uint64_t deadline;
    size_t received, prompt_bytes, output_start, output_size;
    unsigned char header[5], output[OUTPUT_BYTES];
    char prompt[PROMPT_BYTES + 1];
} TcpClient;

struct TcpServer {
    pthread_mutex_t lock;
    pthread_cond_t queued;
    TcpClient *head, **tail;
    TcpClient clients[CLIENTS];
    int listener, output_wake, cancel_wake, max_new, trace;
    bool stop;
    NvTcpBackend backend;
    NvEngine *engine;
    const NvTokenizer *tokenizer;
    NvSampling sampling;
};

int nv_tcp_stopping(void *context);
int nv_tcp_ready(void *context);
uint64_t nv_tcp_now_ms(void);
void nv_tcp_wake(int fd);
void nv_tcp_drain(int fd);
TcpClient *nv_tcp_accept(TcpServer *server, int fd);
void nv_tcp_stop_clients(TcpServer *server);
int nv_tcp_socket_ready(void *context, int poller, void *connection, uint32_t events);

/* These functions run on the network thread with server->lock held.
 * Pending operations pin the descriptor and slot after logical disconnect. */
void nv_tcp_disconnect(TcpServer *server, TcpClient *client);
void nv_tcp_release_io(TcpClient *client, unsigned operation);
uint32_t nv_tcp_interest(TcpServer *server, TcpClient *client, uint64_t now);
size_t nv_tcp_input(TcpClient *client, void **buffer);
void nv_tcp_received(TcpServer *server, TcpClient *client, ssize_t count);
size_t nv_tcp_output(const TcpClient *client, const void **buffer);
void nv_tcp_sent(TcpServer *server, TcpClient *client, ssize_t count);

int nv_tcp_ntyco_run(TcpServer *server);
#ifdef NANO_WITH_TCP_PROACTOR
int nv_tcp_proactor_run(TcpServer *server);
#endif

#endif
