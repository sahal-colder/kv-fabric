/* Read-only sliding-window reference. No RPC, record CRC, payload copies or
 * worker handoffs. Validate every retained DMA buffer after draining, outside
 * timing. Only the protected runner establishes physical identity/region. */
#define _GNU_SOURCE
#include <spdk/bdev.h>
#include <spdk/env.h>
#include <spdk/event.h>
#include <liburing.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
enum { MAX_QD=128, HIST=10001 };
typedef struct context context;
typedef struct { context *c;void *data;uint64_t start;unsigned index; } slot;
struct context {
    uint64_t offset,capacity,deadline,start,end,count,seed,hist[HIST];
    double cpu_begin,cpu_end;
    size_t bytes;unsigned qd,active,high;int failed;
    slot slots[MAX_QD];
    struct spdk_bdev_desc *desc;struct spdk_io_channel *channel;
    const char *bdev;
};
static uint64_t now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static double cpu(void){struct timespec t;clock_gettime(CLOCK_PROCESS_CPUTIME_ID,&t);return t.tv_sec+t.tv_nsec*1e-9;}
static uint64_t number(const char *s){char *end;errno=0;unsigned long long n=strtoull(s,&end,10);if(errno||!*s||*s=='-'||*end)exit(2);return n;}
static uint64_t address(context *c){c->seed^=c->seed<<13;c->seed^=c->seed>>7;c->seed^=c->seed<<17;return c->offset+(c->seed%(c->capacity/c->bytes))*c->bytes;}
static void count(slot *s){context *c=s->c;uint64_t us=(now()-s->start)/1000;++c->hist[us<HIST?us:HIST-1];++c->count;}
static int verify(context *c){for(unsigned j=0;j<c->qd;++j)for(size_t i=0;i<c->bytes;++i) {
    unsigned n=(unsigned)(i%4096);if(((unsigned char *)c->slots[j].data)[i]!=(unsigned char)((n*61u)^(n>>8)))return 0;
}return 1;}
static void stop_spdk(context *c,int rc) {
    if(c->channel){spdk_put_io_channel(c->channel);c->channel=NULL;}
    if(c->desc){spdk_bdev_close(c->desc);c->desc=NULL;}
    spdk_app_stop(rc);
}
static void issue(slot *s);
static void done(struct spdk_bdev_io *io,bool ok,void *arg){
    slot *s=arg;context *c=s->c;spdk_bdev_free_io(io);--c->active;
    if(ok)count(s);else c->failed=1;
    if(!c->failed && now()<c->deadline)issue(s);
    if(!c->active){c->end=now();c->cpu_end=cpu();stop_spdk(c,c->failed?1:0);}
}
static void issue(slot *s){context *c=s->c;s->start=now();
    int err=spdk_bdev_read(c->desc,c->channel,s->data,address(c),c->bytes,done,s);
    if(err)c->failed=1;else {++c->active;if(c->active>c->high)c->high=c->active;}
}
static void event(enum spdk_bdev_event_type type,struct spdk_bdev *bdev,void *arg){(void)bdev;if(type==SPDK_BDEV_EVENT_REMOVE)((context *)arg)->failed=1;}
static void start_spdk(void *arg){context *c=arg;
    if(spdk_bdev_open_ext(c->bdev,false,event,c,&c->desc))goto fail;
    struct spdk_bdev *b=spdk_bdev_desc_get_bdev(c->desc);uint32_t sector=spdk_bdev_get_block_size(b);
    if(!sector || 4096%sector || c->offset>spdk_bdev_get_num_blocks(b)*sector ||
        c->capacity>spdk_bdev_get_num_blocks(b)*sector-c->offset)goto fail;
    c->channel=spdk_bdev_get_io_channel(c->desc);if(!c->channel)goto fail;
    for(unsigned i=0;i<c->qd;++i){c->slots[i].data=spdk_dma_zmalloc(c->bytes,4096,NULL);if(!c->slots[i].data)goto fail;}
    uint64_t duration=c->deadline;c->cpu_begin=cpu();c->start=now();c->deadline=c->start+duration;
    for(unsigned i=0;i<c->qd && !c->failed;++i)issue(&c->slots[i]);
    if(!c->active)goto fail;
    return;
fail:c->failed=1;stop_spdk(c,1);
}
static int run_uring(context *c,const char *target){
    int fd=-1;
    /* Deferred fput/udev may briefly retain the previous exclusive block open. */
    for(unsigned i=0;i<200;++i){fd=open(target,O_RDONLY|O_DIRECT|O_CLOEXEC|O_EXCL);
        if(fd>=0 || errno!=EBUSY)break;
        usleep(10000);}
    if(fd<0){perror("open");return 1;}
    struct io_uring ring;int rc=io_uring_queue_init(c->qd,&ring,0);if(rc){close(fd);return 1;}
    struct iovec v[MAX_QD];
    for(unsigned i=0;i<c->qd;++i){if(posix_memalign(&c->slots[i].data,4096,c->bytes))return 1;v[i]=(struct iovec){c->slots[i].data,c->bytes};}
    if(io_uring_register_files(&ring,&fd,1)||io_uring_register_buffers(&ring,v,c->qd))return 1;
    uint64_t duration=c->deadline;c->cpu_begin=cpu();c->start=now();c->deadline=c->start+duration;
    c->active=c->high=c->qd;
    for(unsigned i=0;i<c->qd;++i){slot *s=&c->slots[i];struct io_uring_sqe *sqe=io_uring_get_sqe(&ring);s->start=now();
        io_uring_prep_read_fixed(sqe,0,s->data,(unsigned)c->bytes,address(c),i);sqe->flags|=IOSQE_FIXED_FILE;io_uring_sqe_set_data(sqe,s);}
    while(c->active){
        int n=io_uring_submit_and_wait(&ring,1);if(n<0){c->failed=1;break;}
        struct io_uring_cqe *cqes[MAX_QD];unsigned ready=io_uring_peek_batch_cqe(&ring,cqes,MAX_QD);
        for(unsigned i=0;i<ready;++i){struct io_uring_cqe *q=cqes[i];slot *s=io_uring_cqe_get_data(q);int result=q->res;io_uring_cqe_seen(&ring,q);--c->active;
            if(result==(int)c->bytes)count(s);else c->failed=1;
            if(!c->failed && now()<c->deadline){struct io_uring_sqe *sqe=io_uring_get_sqe(&ring);if(!sqe){c->failed=1;continue;}
                s->start=now();io_uring_prep_read_fixed(sqe,0,s->data,(unsigned)c->bytes,address(c),s->index);
                sqe->flags|=IOSQE_FIXED_FILE;io_uring_sqe_set_data(sqe,s);++c->active;}
        }
    }
    c->end=now();c->cpu_end=cpu();io_uring_queue_exit(&ring);close(fd);return c->failed;
}
static uint64_t percentile(context *c,unsigned percent){uint64_t total=0,target=(c->count*percent+99)/100;
    for(unsigned i=0;i<HIST;++i){total+=c->hist[i];if(total>=target)return i;}return HIST-1;}
int main(int argc,char **argv){
    if(argc!=10){fprintf(stderr,"usage: %s spdk|uring TARGET BDEV OFFSET CAPACITY BYTES QD SECONDS OUTPUT.json\n",argv[0]);return 2;}
    int spdk=!strcmp(argv[1],"spdk");if(!spdk && strcmp(argv[1],"uring"))return 2;
    context c={.offset=number(argv[4]),.capacity=number(argv[5]),.bytes=number(argv[6]),.qd=(unsigned)number(argv[7]),
        .deadline=number(argv[8])*1000000000,.seed=20261130,.bdev=argv[3]};
    if(!c.bytes || c.bytes%4096 || c.bytes>1048576 || c.capacity<c.bytes || c.capacity%4096 || c.offset%4096 ||
        c.offset>INT64_MAX || c.capacity>INT64_MAX-c.offset || !c.qd || c.qd>MAX_QD || !c.deadline || c.deadline>10000000000ull)return 2;
    for(unsigned i=0;i<c.qd;++i){c.slots[i].c=&c;c.slots[i].index=i;}
    cpu_set_t cpus;CPU_ZERO(&cpus);CPU_SET(2,&cpus);if(sched_setaffinity(0,sizeof(cpus),&cpus)){perror("affinity");return 1;}
    int rc;
    if(spdk){struct spdk_app_opts opts;spdk_app_opts_init(&opts,sizeof(opts));opts.name="kvf_native_ceiling";
        opts.json_config_file=argv[2];opts.reactor_mask="0x4";opts.rpc_addr=NULL;opts.disable_signal_handlers=true;
        opts.iova_mode="va";opts.base_virtaddr=0x2000000000ull;opts.mem_size=(int)(256+(c.qd*c.bytes+1048575)/1048576);opts.num_entries=0;opts.env_context="--legacy-mem";
        rc=spdk_app_start(&opts,start_spdk,&c);
    }else rc=run_uring(&c,argv[2]);
    if(!rc && !verify(&c)){fprintf(stderr,"retained DMA payload mismatch\n");rc=1;}
    if(!rc){double seconds=(c.end-c.start)*1e-9;FILE *f=fopen(argv[9],"w");if(!f)rc=1;else{
        fprintf(f,"{\"backend\":\"%s\",\"bytes\":%zu,\"qd\":%u,\"seconds\":%.9f,\"operations\":%llu,\"mib_s\":%.6f,\"cpu_seconds\":%.9f,\"p50_us_bucket\":%llu,\"p99_us_bucket\":%llu,\"max_inflight\":%u,\"verified_final_dma_bytes\":%zu,\"latency_histogram_us\":[",argv[1],c.bytes,c.qd,seconds,(unsigned long long)c.count,c.count*c.bytes/seconds/1048576.,c.cpu_end-c.cpu_begin,(unsigned long long)percentile(&c,50),(unsigned long long)percentile(&c,99),c.high,c.qd*c.bytes);
        for(unsigned i=0;i<HIST;++i)fprintf(f,"%s%llu",i?",":"",(unsigned long long)c.hist[i]);
        fprintf(f,"]}\n");fclose(f);}}
    if(spdk){if(c.channel)spdk_put_io_channel(c.channel);if(c.desc)spdk_bdev_close(c.desc);
        for(unsigned i=0;i<c.qd;++i)spdk_dma_free(c.slots[i].data);
        spdk_app_fini();}
    else for(unsigned i=0;i<c.qd;++i)free(c.slots[i].data);
    return rc;
}
