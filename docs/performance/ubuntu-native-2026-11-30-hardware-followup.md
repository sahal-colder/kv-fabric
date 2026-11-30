# 原生 Ubuntu 硬件补测与单机多进程对照（2026-11-30）

测试日期 2026-11-30，Australia/Perth。按用户后续确定的**仅这一台 Linux、独立进程**范围完成：真实 Samsung NVMe 的 SPDK PCIe/io_uring 只读对照、原生 Soft-RoCE 多进程传输，以及同一张 GPU 的 CUDA IPC/Host staging 对照。双机物理 RDMA、GPUDirect RDMA、多 GPU 的硬件条件没有因进程数量增加而改变。

生产代码被测 SHA 仍为 `6cfe03365f42ef1e84021c88867c6b4edc63fc1d`；补测开始时 main 为报告提交 `e5476c9a2529d2033f4e51737a8f4a87ae36b0e5`，两者差异仅为报告与 CSV。使用上一轮由被测 SHA 构建的库，外部工具/日志/原始盘快照/构建均在仓库外 `work/hardware-followup/`。本轮没有修改或提交生产代码。

## 更正与实际设备

此前报告仅从 `lsblk` 得出无专用盘的结论不完整：PCIe `0000:07:00.0` 还有 **SAMSUNG MZVLQ512HALU-00000，512110190592 bytes（476.94 GiB）**，已绑定 vfio-pci，因此不显示为内核块设备。现有 root 管理的 `kvfabric-spdk-samsung.service` 明确将它分配为专用 SPDK 盘，独占 IOMMU group 16。本轮核对服务、当前 boot 的设备状态、PCI 地址、序列号（仅存本机日志），并确认 VFIO 无其他进程占用。

UMIS 系统盘及其 ext4/NTFS 分区保持原样；此前系统盘上的私有文件后端测量仍然有效，与本次裸盘结果分开。主机为原生 Ubuntu 22.04.5 / Linux 6.8.0-149-generic、i7-13700H、约 15.35 GiB RAM、单张 RTX 4060 Laptop 8188 MiB。GCC11.4/CMake3.22、NVCC13.4.92/Driver615.71.09、SPDK27.01-pre 4828014/DPDK25.11、liburing2.9，与主报告相同。

## 同盘 SPDK PCIe vs io_uring：只读矩阵

访问范围为已有专用区域 `[1073741824,1207959552)`，128 MiB；原有内容不预写、不格式化、不丢弃、不恢复写盘。SPDK 使用真实 `Samsungn1` PCIe bdev→VFIO/IOMMU→NVMe，无文件系统；io_uring 通过同一控制器恢复内核 nvme 驱动后，独占 O_RDONLY/O_DIRECT 打开同一 namespace，fixed file + registered buffers→内核 NVMe，无文件后端。SPDK bdev 以 read-only descriptor 打开；外部工具源码无任何 NVMe write、pwrite 或 io_uring write 入口。

SPDK 使用已有 2 MiB hugepages、VA IOVA、base VA 0x1000000000、单个 CPU2 reactor；io_uring 同样绑 CPU2、单个提交进程，普通 completion（不启用 SQPOLL/IOPOLL）。块大小 4/128/1024 KiB，QD1/32，均为固定 seed=20261130 的均匀随机对齐读取。每 cell 单独预热 1 秒、正式 3 秒，3 轮后端顺序 SPDK→uring、uring→SPDK、SPDK→uring，初始矩阵的 36 个正式窗口与 36 个预热窗口均成功；发现1MiB/QD32的10ms直方图量程不足后，保留旧记录，扩至100ms，仅对该cell补跑6个正式/6个预热窗口。下表与CSV采用最终每cell三轮、共36个正式窗口；不是把被截断分位数当作精确值。SPDK/内核两种驱动不能同时拥有同一控制器，因而按轮切换。未锁频，系统仍运行桌面。

读取完成数和实际 max_inflight 逐窗口检查。每个窗口结束后逐字节验证所有保留的 QD 个 DMA buffer，参考是本轮开始前读取的完整区域快照；不是每一次 I/O 都在计时中做 CRC。性能路径没有 RPC、记录头、CRC 或 Worker handoff，因此不能直接与主报告共享 KV 服务吞吐相比。

表中 MiB/s 与进程平均 CPU 核数为 3 个窗口的中位数；P50/P95 为合并三个窗口的 I/O 延迟直方图分位数，1 µs 桶；原30个采纳窗口上限10000µs，补测6个窗口上限100000µs，最后一桶为overflow，P50/P95均未截断；逐轮窗口和 overflow 计数全部在 CSV，未平均多个 P95。进程 CPU 包含本进程系统态，不含其他内核 worker/IRQ 的全部开销，不能当作全机 CPU 节约。

| 块 KiB | QD | 后端 | MiB/s 中位数 | P50/P95 µs 桶 | 进程平均核数 | 完成读取数 |
|---|---|---|---|---|---|---|
| 4 | 1 | spdk | 70.574 | 55/56 | 1.000 | 162617 |
| 4 | 1 | uring | 65.283 | 59/61 | 0.036 | 150536 |
| 4 | 32 | spdk | 830.006 | 129/302 | 1.000 | 1912693 |
| 4 | 32 | uring | 827.848 | 130/298 | 0.404 | 1904953 |
| 128 | 1 | spdk | 832.748 | 149/151 | 1.000 | 59960 |
| 128 | 1 | uring | 766.944 | 159/182 | 0.064 | 55141 |
| 128 | 32 | spdk | 2242.378 | 1776/1935 | 1.000 | 161561 |
| 128 | 32 | uring | 2240.830 | 1779/1939 | 0.125 | 161476 |
| 1024 | 1 | spdk | 1695.474 | 586/592 | 1.000 | 15262 |
| 1024 | 1 | uring | 1414.576 | 701/734 | 0.085 | 12732 |
| 1024 | 32 | spdk | 2259.469 | 14040/14658 | 1.000 | 20427 |
| 1024 | 32 | uring | 1756.005 | 18367/18708 | 0.089 | 15893 |

区域现有数据的零字节比例为 100.000000%；未做写满盘/稳态预处理。若区域原本为零/释放态 LBA，控制器可能采用不同的读取路径，本结果不能当作预填满整个 SSD 的随机读上限。样本窗口较短、区域小、温度/频率未固定，适用范围限定为本机当前内容和这些参数。

数据完整性：两次矩阵各自包含 SPDK 前、内核前、内核后、SPDK 后扫描，共八次完整 128 MiB 扫描 SHA256 均为 `254bcc3fc4f27172636df4bf32de9f107f620d559b20d760197e452b97453917`，全部一致；共42个正式/42个预热窗口均无 I/O/数据校验失败；6个量程不足的旧窗口仅作诊断保留。最终服务 active、驱动 vfio-pci、VFIO 恢复到原有状态，无其他设备被解绑。原始快照仅存本机，未上传。

## 单机 Soft-RoCE 多进程复测

使用任务独占 veth + 原生 rdma_rxe，MTU1500 / active_mtu1024；source、consumer、目录均为独立进程，数据面使用 RXE，控制面 TCP。先 CPU/CUDA 各 30 次严格回传，共 60/60 成功；再对 256 KiB/4 MiB/16 MiB payload，各设备/传输 30 样本，TCP/RXE 逐组交替，总计 360/360 全字节校验成功。每次新 consumer，预热0、包含冷建连；明确禁止 TCP fallback，并逐日志核对 RDMA_RSOCKET。

TRANSFER 时窗包括目录、建连、source snapshot、CRC、接收、destination commit；排除进程启动/文件输出。CUDA 仍走 Host staging。以下单位 µs，有效 GiB/s 按 payload/P50 计算，不是裸链路或 LLM TTFT。

| 设备 | MiB | 传输 | P50/P95 µs | 有效 GiB/s |
|---|---|---|---|---|
| cpu | 0.250 | TCP | 1013/1386 | 0.241 |
| cpu | 0.250 | RDMA_RSOCKET | 2936/3356 | 0.083 |
| cuda | 0.250 | TCP | 1039/1394 | 0.235 |
| cuda | 0.250 | RDMA_RSOCKET | 3203/3666 | 0.076 |
| cpu | 4.000 | TCP | 3555/4263 | 1.099 |
| cpu | 4.000 | RDMA_RSOCKET | 10696/12441 | 0.365 |
| cuda | 4.000 | TCP | 3267/4471 | 1.196 |
| cuda | 4.000 | RDMA_RSOCKET | 11107/12283 | 0.352 |
| cpu | 16.000 | TCP | 11801/14960 | 1.324 |
| cpu | 16.000 | RDMA_RSOCKET | 33050/37957 | 0.473 |
| cuda | 16.000 | TCP | 10647/13150 | 1.468 |
| cuda | 16.000 | RDMA_RSOCKET | 35998/38483 | 0.434 |

RXE/veth 在测试结束由 trap 清理；未把同机软件协议栈称为双机物理 RDMA。与上一轮一样，RXE 本机结果不支持“RDMA 必然更快”的结论。

## GPU 独立进程与硬件能力

CUDA 枚举为 1 张 GPU；`cudaDeviceGetAttribute(cudaDevAttrGPUDirectRDMASupported)` 调用成功、返回 0；初始 PCIe/ibv 设备枚举没有物理 RDMA HCA。两个 CUDA 进程在同一设备上运行，并未产生第二张 GPU。单机同 GPU CUDA IPC 与 Host staging 已完成 180 次逐字节一致性和时延采样，详见 [WarpInfer 平台补测](https://github.com/sahal-colder/WarpInfer/blob/main/docs/performance/ubuntu-native-2026-11-30-hardware-followup.md)。这项微基准独立于项目推理引擎。

## 复现与工具

先按主报告构建被测 SHA。使用新 RUN 目录；下方原生只读工具由 `tools/kvf_native_ceiling.c` 派生，增加完整快照、对照任意原内容、保留最终读地址和读取后校验，计时/滑动窗口逻辑保持原样。它不链接改动后的生产代码。源码附于本报告，可直接保存到 RUN，按已有 `kvf_native_ceiling` 目标 flags.make 编译，替换 link.txt 中的测试对象与输出路径后链接。

```bash
# 工具先 snapshot 模式保存原内容；snapshot 只向 RUN 中的普通文件写入
"$READONLY" snapshot /etc/kvfabric/spdk-samsung.json Samsungn1 1073741824 134217728 1048576 1 1 "$RUN/reference.bin"
export KVF_READONLY_REFERENCE="$RUN/reference.bin"
# 每 cell warmup=1 秒、measured=3 秒；三轮后端顺序见上文，每次独立 JSON
"$READONLY" spdk /etc/kvfabric/spdk-samsung.json Samsungn1 1073741824 134217728 131072 32 3 "$RUN/spdk.json"
sudo systemctl stop kvfabric-spdk-samsung.service
# 按序列号重新识别此专用盘 namespace，确认无挂载/swap/holder/打开进程；不要硬编码 nvme 编号
sudo env KVF_READONLY_REFERENCE="$RUN/reference.bin" "$READONLY" uring "$DEDICATED_NAMESPACE" Samsungn1 1073741824 134217728 131072 32 3 "$RUN/uring.json"
sudo systemctl start kvfabric-spdk-samsung.service
# 所有路径均完整前后扫描，比较 SHA256，再确认原驱动与服务已恢复
sudo bash "$SRC/scripts/perf_softroce_setup.sh" setup
python3 "$SRC/tests/worker/test_rdma_roundtrip.py" --build "$BUILD" --address 198.19.77.1 --rounds 30 --out "$RUN/rxe-strict"
python3 "$SRC/scripts/bench_rdma_payload.py" --build "$BUILD" --address 198.19.77.1 --rounds 30 --out "$RUN/rxe-payload"
sudo bash "$SRC/scripts/perf_softroce_setup.sh" cleanup
```

量程校正工具源码 SHA256：`437ffcb8f1a4583426cd4e42d01681475ba24c1ee9b23101d10f20db1c98f491`；原10ms工具SHA256：`2b24e1f8f31d244616821a720d3649eb5ea4f3f68113e6cc80e68e73083f9723`。完整工具源代码如下；`snapshot` 输出是私有本地文件，正式模式只能读取设备。

```c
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
enum { MAX_QD=128, HIST=100001 };
typedef struct context context;
typedef struct { context *c;void *data;uint64_t start;unsigned index;uint64_t offset; } slot;
struct context {
    uint64_t offset,capacity,deadline,start,end,count,seed,hist[HIST];
    double cpu_begin,cpu_end;
    size_t bytes;unsigned qd,active,high;int failed;
    slot slots[MAX_QD];
    struct spdk_bdev_desc *desc;struct spdk_io_channel *channel;
    const char *bdev;unsigned char *reference;int snapshot;FILE *snapshot_file;uint64_t snapshot_pos;
};
static uint64_t now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static double cpu(void){struct timespec t;clock_gettime(CLOCK_PROCESS_CPUTIME_ID,&t);return t.tv_sec+t.tv_nsec*1e-9;}
static uint64_t number(const char *s){char *end;errno=0;unsigned long long n=strtoull(s,&end,10);if(errno||!*s||*s=='-'||*end)exit(2);return n;}
static uint64_t address(context *c){c->seed^=c->seed<<13;c->seed^=c->seed>>7;c->seed^=c->seed<<17;return c->offset+(c->seed%(c->capacity/c->bytes))*c->bytes;}
static void count(slot *s){context *c=s->c;uint64_t us=(now()-s->start)/1000;++c->hist[us<HIST?us:HIST-1];++c->count;}
static int verify(context *c){
    for(unsigned j=0;j<c->qd;++j){slot *s=&c->slots[j];
        if(s->offset<c->offset || s->offset-c->offset>c->capacity-c->bytes || memcmp(s->data,c->reference+s->offset-c->offset,c->bytes))return 0;
    }return 1;
}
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
    int err=spdk_bdev_read(c->desc,c->channel,s->data,(s->offset=address(c)),c->bytes,done,s);
    if(err)c->failed=1;else {++c->active;if(c->active>c->high)c->high=c->active;}
}
static void event(enum spdk_bdev_event_type type,struct spdk_bdev *bdev,void *arg){(void)bdev;if(type==SPDK_BDEV_EVENT_REMOVE)((context *)arg)->failed=1;}
static void snapshot_done(struct spdk_bdev_io *io,bool ok,void *arg){
    context *c=arg;spdk_bdev_free_io(io);
    if(!ok || fwrite(c->slots[0].data,1,c->bytes,c->snapshot_file)!=c->bytes){c->failed=1;stop_spdk(c,1);return;}
    c->snapshot_pos+=c->bytes;
    if(c->snapshot_pos==c->capacity){stop_spdk(c,0);return;}
    if(spdk_bdev_read(c->desc,c->channel,c->slots[0].data,c->offset+c->snapshot_pos,c->bytes,snapshot_done,c)){c->failed=1;stop_spdk(c,1);}
}
static void start_spdk(void *arg){context *c=arg;
    if(spdk_bdev_open_ext(c->bdev,false,event,c,&c->desc))goto fail;
    struct spdk_bdev *b=spdk_bdev_desc_get_bdev(c->desc);uint32_t sector=spdk_bdev_get_block_size(b);
    if(!sector || 4096%sector || c->offset>spdk_bdev_get_num_blocks(b)*sector ||
        c->capacity>spdk_bdev_get_num_blocks(b)*sector-c->offset)goto fail;
    c->channel=spdk_bdev_get_io_channel(c->desc);if(!c->channel)goto fail;
    for(unsigned i=0;i<c->qd;++i){c->slots[i].data=spdk_dma_zmalloc(c->bytes,4096,NULL);if(!c->slots[i].data)goto fail;}
    if(c->snapshot){
        if(spdk_bdev_read(c->desc,c->channel,c->slots[0].data,c->offset,c->bytes,snapshot_done,c))goto fail;
        return;
    }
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
        io_uring_prep_read_fixed(sqe,0,s->data,(unsigned)c->bytes,(s->offset=address(c)),i);sqe->flags|=IOSQE_FIXED_FILE;io_uring_sqe_set_data(sqe,s);}
    while(c->active){
        int n=io_uring_submit_and_wait(&ring,1);if(n<0){c->failed=1;break;}
        struct io_uring_cqe *cqes[MAX_QD];unsigned ready=io_uring_peek_batch_cqe(&ring,cqes,MAX_QD);
        for(unsigned i=0;i<ready;++i){struct io_uring_cqe *q=cqes[i];slot *s=io_uring_cqe_get_data(q);int result=q->res;io_uring_cqe_seen(&ring,q);--c->active;
            if(result==(int)c->bytes)count(s);else c->failed=1;
            if(!c->failed && now()<c->deadline){struct io_uring_sqe *sqe=io_uring_get_sqe(&ring);if(!sqe){c->failed=1;continue;}
                s->start=now();io_uring_prep_read_fixed(sqe,0,s->data,(unsigned)c->bytes,(s->offset=address(c)),s->index);
                sqe->flags|=IOSQE_FIXED_FILE;io_uring_sqe_set_data(sqe,s);++c->active;}
        }
    }
    c->end=now();c->cpu_end=cpu();io_uring_queue_exit(&ring);close(fd);return c->failed;
}
static uint64_t percentile(context *c,unsigned percent){uint64_t total=0,target=(c->count*percent+99)/100;
    for(unsigned i=0;i<HIST;++i){total+=c->hist[i];if(total>=target)return i;}return HIST-1;}
int main(int argc,char **argv){
    if(argc!=10){fprintf(stderr,"usage: %s spdk|uring TARGET BDEV OFFSET CAPACITY BYTES QD SECONDS OUTPUT.json\n",argv[0]);return 2;}
    int snapshot=!strcmp(argv[1],"snapshot");int spdk=snapshot||!strcmp(argv[1],"spdk");if(!spdk && strcmp(argv[1],"uring"))return 2;
    context c={.offset=number(argv[4]),.capacity=number(argv[5]),.bytes=number(argv[6]),.qd=(unsigned)number(argv[7]),
        .deadline=number(argv[8])*1000000000,.seed=20261130,.bdev=argv[3]};
    if(!c.bytes || c.bytes%4096 || c.bytes>1048576 || c.capacity<c.bytes || c.capacity%4096 || c.offset%4096 ||
        c.offset>INT64_MAX || c.capacity>INT64_MAX-c.offset || !c.qd || c.qd>MAX_QD || !c.deadline || c.deadline>10000000000ull)return 2;
    for(unsigned i=0;i<c.qd;++i){c.slots[i].c=&c;c.slots[i].index=i;}
    cpu_set_t cpus;CPU_ZERO(&cpus);CPU_SET(2,&cpus);if(sched_setaffinity(0,sizeof(cpus),&cpus)){perror("affinity");return 1;}
    int rc;c.snapshot=snapshot;
    if(snapshot){c.snapshot_file=fopen(argv[9],"wbx");if(!c.snapshot_file)return 1;}
    else {
        const char *path=getenv("KVF_READONLY_REFERENCE");if(!path)return 2;
        FILE *f=fopen(path,"rb");c.reference=malloc(c.capacity);
        if(!f||!c.reference||fread(c.reference,1,c.capacity,f)!=c.capacity||fgetc(f)!=EOF)return 2;
        fclose(f);
    }
    if(spdk){struct spdk_app_opts opts;spdk_app_opts_init(&opts,sizeof(opts));opts.name="kvf_native_ceiling";
        opts.json_config_file=argv[2];opts.reactor_mask="0x4";opts.rpc_addr=NULL;opts.disable_signal_handlers=true;
        opts.iova_mode="va";opts.base_virtaddr=0x1000000000ull;opts.mem_size=(int)(256+(c.qd*c.bytes+1048575)/1048576);opts.num_entries=0;opts.env_context="--legacy-mem";
        rc=spdk_app_start(&opts,start_spdk,&c);
    }else rc=run_uring(&c,argv[2]);
    if(!snapshot && !rc && !verify(&c)){fprintf(stderr,"retained DMA payload mismatch\n");rc=1;}
    if(!snapshot && !rc){double seconds=(c.end-c.start)*1e-9;FILE *f=fopen(argv[9],"w");if(!f)rc=1;else{
        fprintf(f,"{\"backend\":\"%s\",\"bytes\":%zu,\"qd\":%u,\"seconds\":%.9f,\"operations\":%llu,\"mib_s\":%.6f,\"cpu_seconds\":%.9f,\"p50_us_bucket\":%llu,\"p99_us_bucket\":%llu,\"max_inflight\":%u,\"verified_final_dma_bytes\":%zu,\"latency_histogram_us\":[",argv[1],c.bytes,c.qd,seconds,(unsigned long long)c.count,c.count*c.bytes/seconds/1048576.,c.cpu_end-c.cpu_begin,(unsigned long long)percentile(&c,50),(unsigned long long)percentile(&c,99),c.high,c.qd*c.bytes);
        for(unsigned i=0;i<HIST;++i)fprintf(f,"%s%llu",i?",":"",(unsigned long long)c.hist[i]);
        fprintf(f,"]}\n");fclose(f);}}
    if(spdk){if(c.channel)spdk_put_io_channel(c.channel);if(c.desc)spdk_bdev_close(c.desc);
        for(unsigned i=0;i<c.qd;++i)spdk_dma_free(c.slots[i].data);
        spdk_app_fini();}
    else for(unsigned i=0;i<c.qd;++i)free(c.slots[i].data);
    if(c.snapshot_file && fclose(c.snapshot_file))rc=1;
    free(c.reference);return rc;
}
```

公开逐轮/逐组证据：

- [NVMe 36 个正式窗口](ubuntu-native-2026-11-30-hardware-followup-nvme-rounds.csv)
- [RXE/TCP 360 个新样本](ubuntu-native-2026-11-30-hardware-followup-rxe-samples.csv)
- [CUDA IPC 180 个样本](ubuntu-native-2026-11-30-hardware-followup-cuda-ipc-samples.csv)

完成状态：真实裸盘只读对照完成；单机 RXE 分进程完成；单 GPU CUDA IPC 完成。双机物理 RDMA、GPUDirect RDMA 数据面、多 GPU 数据面仍未测，原因分别是用户仅使用本机、无物理 HCA/本 GPU GDR 标志为0、只枚举到1张GPU。没有用多进程结果填写这些硬件项目为通过。
