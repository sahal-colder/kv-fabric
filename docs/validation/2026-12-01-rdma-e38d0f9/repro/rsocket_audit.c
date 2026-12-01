#define _GNU_SOURCE
#include <rdma/rsocket.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static pthread_once_t once=PTHREAD_ONCE_INIT;
static int (*real_socket)(int,int,int),(*real_connect)(int,const struct sockaddr*,socklen_t),(*real_accept)(int,struct sockaddr*,socklen_t*);
static ssize_t (*real_send)(int,const void*,size_t,int),(*real_recv)(int,void*,size_t,int);
static _Atomic unsigned long sockets,connects,accepts,sends,recvs,sent_bytes,received_bytes;
static void init(void) {
    real_socket=dlsym(RTLD_NEXT,"rsocket");real_connect=dlsym(RTLD_NEXT,"rconnect");real_accept=dlsym(RTLD_NEXT,"raccept");
    real_send=dlsym(RTLD_NEXT,"rsend");real_recv=dlsym(RTLD_NEXT,"rrecv");
    if(!real_socket||!real_connect||!real_accept||!real_send||!real_recv)_exit(190);
}
int rsocket(int domain,int type,int protocol) {pthread_once(&once,init);atomic_fetch_add(&sockets,1);return real_socket(domain,type,protocol);}
int rconnect(int fd,const struct sockaddr*addr,socklen_t size) {pthread_once(&once,init);atomic_fetch_add(&connects,1);return real_connect(fd,addr,size);}
int raccept(int fd,struct sockaddr*addr,socklen_t*size) {pthread_once(&once,init);atomic_fetch_add(&accepts,1);return real_accept(fd,addr,size);}
ssize_t rsend(int fd,const void*buf,size_t size,int flags) {pthread_once(&once,init);atomic_fetch_add(&sends,1);ssize_t n=real_send(fd,buf,size,flags);if(n>0)atomic_fetch_add(&sent_bytes,(unsigned long)n);return n;}
ssize_t rrecv(int fd,void*buf,size_t size,int flags) {pthread_once(&once,init);atomic_fetch_add(&recvs,1);ssize_t n=real_recv(fd,buf,size,flags);if(n>0)atomic_fetch_add(&received_bytes,(unsigned long)n);return n;}
__attribute__((destructor)) static void finish(void) {
    const char*dir=getenv("KVF_RDMA_AUDIT_DIR");if(!dir)return;
    char name[2048];snprintf(name,sizeof(name),"%s/%ld.json",dir,(long)getpid());FILE*f=fopen(name,"w");if(!f)return;
    fprintf(f,"{\"pid\":%ld,\"rsocket_calls\":%lu,\"rconnect_calls\":%lu,\"raccept_calls\":%lu,\"rsend_calls\":%lu,\"rrecv_calls\":%lu,\"sent_bytes\":%lu,\"received_bytes\":%lu}\n",(long)getpid(),atomic_load(&sockets),atomic_load(&connects),atomic_load(&accepts),atomic_load(&sends),atomic_load(&recvs),atomic_load(&sent_bytes),atomic_load(&received_bytes));fclose(f);
}
