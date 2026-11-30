#ifndef NANO_TCP_H
#define NANO_TCP_H

#include "nv.h"

typedef enum { NV_TCP_REACTOR, NV_TCP_PROACTOR, NV_TCP_NTYCO } NvTcpBackend;

int nv_tcp_parse_backend(const char *name, NvTcpBackend *out);
int nv_tcp_serve(NvEngine *engine, const NvTokenizer *tokenizer, const char *endpoint,
                 NvTcpBackend backend, int max_new, NvSampling sampling, int trace);

#endif
