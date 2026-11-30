# 原生 Ubuntu 性能实测：KV-Fabric（2026-11-30）

测试日期：2026-11-30，Australia/Perth。被测 GitHub main 完整 SHA：`6cfe03365f42ef1e84021c88867c6b4edc63fc1d`。原 Infra remote 正确但分支为 `codex/spdk-uring-raw-compare`，有大量修改和未跟踪文件；原目录完整保留。本次独立 clone，测试前 `git status --porcelain` 为空，生产代码未修改。

本报告数字全部来自本次实测。原始日志、构建、权重、临时模型、profiler 文件和私有测试文件位于仓库外的任务 `work/` 或 `/tmp`；仅提交报告与脱敏 CSV。没有使用历史性能结果填充缺失场景。

## 主机、软件与后端

原生 Ubuntu 22.04.5 LTS，Linux `6.8.0-149-generic` x86_64，`systemd-detect-virt=none`；i7-13700H，14 核 / 20 线程；RAM 16,090,580 KiB，约 15.35 GiB。RTX 4060 Laptop GPU，8188 MiB，CC 8.9；Driver 615.71.09，NVCC 13.4.92。GCC 11.4.0，CMake 3.22.1，Python 3.12.15，OpenBLAS 0.3.20（pthread；性能子进程 `OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1`）。

主矩阵文件后端所在的系统 NVMe：`UMIS RPEYJ1T24MKN2QWY`，953.9 GiB；测试私有文件位于该盘 Ubuntu ext4 分区，主矩阵未使用裸盘区域。后续 PCIe 复查发现另有 VFIO 专用 Samsung 盘，真实只读对照见本报告末尾补测链接。该文件主矩阵保持系统盘原驱动和业务数据，没有对系统盘执行解绑、格式化或裸设备读写。临时 benchmark 文件用独占新建的普通文件，结果保存后删除。

io_uring SDK 为 liburing 2.9（满足 >=2.3），实际 `direct-uring-fixed`；SPDK 日志为 v27.01-pre、git short SHA `4828014`，DPDK 25.11.0，使用已安装 `/opt/spdk` SDK。不能把 pkg-config 的单个 ABI 模块版本（如 spdk_bdev 20.1）写成 SPDK 发布版本。SPDK 本轮功能测试覆盖 Malloc bdev，性能使用 **AIO file bdev**，均 no-huge/no-pci；本主矩阵未测 SPDK 直连 NVMe；追加只读实测见补测报告。

RDMA SDK 可编译链接 rsockets。初始主机无 RDMA 设备；经主机 root 授权加载原生 `rdma_rxe`，创建本任务 veth 与 `kvf_audit_rxe`，IPv4 `198.19.77.1`，设备 ACTIVE / LINK_UP、Ethernet，veth MTU1500、RXE active_mtu1024。这是同机 Linux Soft-RoCE，数据端点为该地址、目录控制面仍为 TCP loopback；不是软件 iWARP、物理 HCA 或双机网络。测试结束已删除 RXE/veth、任务状态文件并卸载本次加载的 RXE 模块，原物理网卡和默认路由未修改。

所有 GPU 测试串行，guard 每秒检查外部 CUDA 计算进程、时钟、温度和内存；桌面图形保留、未锁频/绑核。系统原有约 1.5 GiB Swap，主机 Swap guard 上限显式设 2048 MiB，可用主存保留 3 GiB、显存保留 1 GiB。笔记本动态频率和共享系统盘限制结果适用范围。

## 构建与正确性

先完成默认 CPU Release：`-DCMAKE_BUILD_TYPE=Release`、CUDA/存储 URING/SPDK 均 OFF、RDMA=AUTO。随后独立联合 Release 构建开启 `MINIINFER_WITH_CUDA`、`NANO_WITH_CUDA`、`MINIINFER_WITH_URING`、`MINIINFER_WITH_SPDK`、`MINIINFER_BUILD_VLLM_BRIDGE`、`MINIINFER_VLLM_CUDA`，CUDA 架构 89；C/CUDA Release 为 -O3/-DNDEBUG，CUDA C++17，无 fast-math，构建并行度 3；CPU 构建并行度 4。OpenBLAS 开启，OpenMP 关闭。CTest 使用 -UNDEBUG 的测试目标，未因 Release 跳过 assert。

| 构建/入口 | 通过 | 失败 | 跳过 |
|---|---:|---:|---:|
| 默认 CPU Release CTest | 23 | 0 | 0 |
| CUDA + io_uring + SPDK 联合 Release CTest | 55 | 0 | 0 |
| 额外 Soft-RoCE 严格字节回传（CPU/CUDA 各 30 次） | 60 | 0 | 0 |
| Soft-RoCE/TCP payload 测量中的逐字节验收 | 360 | 0 | 0 |
| 同模型跨 Worker 生成样本（CPU/CUDA 各 3 模式 × 30） | 180 | 0 | 0 |

CPU 和联合构建的跨 Worker 前缀推理、remote_restart、Reactor、Proactor、NtyCo 均通过。联合构建还覆盖真实 CUDA 边界/生命周期、remote_e2e_cuda、nano_remote_inference_cuda、io_uring 异步 QD1/4/8/16/32/64/128、SQPOLL QD1/32/128、SPDK Malloc 生命周期/故障及异步窗口、AIO 文件共享服务。共享服务用例核对 producer 退出后读取、4 个并发进程、隔离/去重、额度、驱逐、CRC 和服务冷重启失效语义。

后端日志实际为 `direct-uring-fixed`，本次性能服务没有回退 POSIX；SPDK 为显式 AIO bdev，不是回退。`remote_audit` 的故障注入测试确实记录 “RDMA_RSOCKET peer transfer failed ... Retrying over TCP”，这是该用例的预期错误恢复，不能当作 RDMA 性能通过证据。后面的 RXE 入口显式 `--no-kv-rdma-fallback`，逐次要求 `active_transport: RDMA_RSOCKET`，因此与此回退记录分开。

## 预训练同模型跨 Worker 前缀复用

stories15M 权重 SHA256 `cd590644d963867a2b6e5a1107f51fad663c41d79c149fbecbbb1f95fa81f49a`，tokenizer SHA256 `50a52ef822ee9e83de5ce9d0be0a025a773d019437f58b5ff9dcafb063ece361`，与 WarpInfer 报告用同一份下载文件。CPU/CUDA 分别比较 cold 完整 Prefill、local 本地前缀、remote 跨进程 TCP 前缀；FP32，B1，目标输入含 BOS 共 24 tokens、输出 8 tokens，temperature=0.7/top-p=0.95/seed=1234/ignore EOS。CUDA 使用 KV-Fabric 内置 nano 引擎，不是 WarpInfer 的 FP16 Graph benchmark。

发布提示为 `('The quick brown fox ' × 4) + 'walks away'`，目标为相同公共前缀加 `jumps high`。页长 4；每次 remote 导入 5 页/20 tokens/276480 bytes，剩余 4 tokens 真实 Prefill。30 轮每轮按 cold/local/remote 循环轮换先后次序；每个 consumer 新建独立 Worker、先做 2 个无关提示预热，local 再预置同一前缀。计时排除模型/Worker 启动，包含当前请求分词/入队、KV 获取、剩余 Prefill 与首 token 采样。所有 180 份 8-token 输出 ID 完全相同，local/remote 的复用计数与实际 Prefill 总数逐样本核对；60 个 remote 样本均无 prefetch failure 或 fallback。

发布者 Worker 和目录在同一设备组的全部 30 轮持续运行；不断重启的是 consumer 进程。此项缓存由存活的发布者持有，没有将发布者/缓存服务重启混入测量。另一个独立共享 SSD 服务基线会在每轮保持服务运行、重启客户端，不把它声称为同一预训练模型的服务端持久化复用。

TTFT 从测试 Worker 开始处理该条 infer 指令至首 token。KV 就绪时间由仓库外仅增加计时日志的 Worker helper，在 `nv_remote_poll` 返回时读取 `remote_resume_ns`（完成 CPU KV commit，CUDA 路径已完成 H2D/同步），减同一请求开始时间；不以 TTFT 或网络阶段耗时冒充 KV 就绪。下表毫秒 P50/P95，分位数采用 nearest-rank；cold/local 不经历远端加载，因此 KV 就绪为不适用。

| 设备 | 模式 | TTFT ms | Prefill 完成 ms | 远端 KV 就绪 ms | 跳过 Prefill tokens |
|---|---|---|---|---|---|
| cpu | cold | 104.825/163.846 | 102.636/161.712 | N/A | 0 |
| cpu | local | 20.440/29.112 | 18.318/26.957 | N/A | 0 |
| cpu | remote | 21.407/30.108 | 19.168/27.940 | 1.492/1.911 | 20 |
| cuda | cold | 12.538/13.464 | 10.410/10.911 | N/A | 0 |
| cuda | local | 4.378/5.052 | 2.211/2.792 | N/A | 0 |
| cuda | remote | 5.529/5.863 | 3.349/3.707 | 1.558/1.924 | 20 |

KV 就绪有效吞吐按每样本 `276480 bytes / kv_ready_ns` 计算，含目录、建连、接收、校验、host staging、CUDA 上传（如有）及提交，不代表裸网络带宽：

| 设备 | 有效 MiB/s P50 | 有效 MiB/s P95 |
|---|---|---|
| cpu | 176.600 | 217.514 |
| cuda | 168.711 | 206.558 |

样本还保留 network receive、CRC、CPU staging、H2D/sync、KV commit、CPU 时间与独立的 page transfer trace（后者保留在本机）。这些阶段可能重叠，不能将阶段分位数相加当作总时间。上述小模型主矩阵未运行 vLLM/Qwen 服务，不能用该表推导大模型 TTFT；后续已在[请求级补测](ubuntu-native-2026-11-30-serving-metrics.md)完成单机 Qwen2.5-3B 长上下文生成与跨 Worker 重启复用。长上下文多机生成及真实生产多租户 workload 仍未测试。

## 可重复文件后端基线（不是裸 NVMe 对比）

使用仓库 `scripts/bench_shared_kv.py`。同一 ext4/同一系统 NVMe 上、两个独立私有 128 MiB 文件；SPDK 为 AIO file bdev，io_uring 为 registered/fixed-buffer O_DIRECT 普通文件。两边相同 payload page=589824 bytes（576 KiB，另有记录头/对齐），backend depth=16、4 个 I/O worker、1 个 write worker、8 个服务 lane、threaded completion、4 个独立 closed-loop 客户端、batch1、100% 随机读、同样的 64 页数据范围（36 MiB）和 seed。实际客户端总并发最多 4，不能称为实测 QD16 饱和吞吐。

每服务先预置 64 页，执行每客户端 20 次读（共 80）预热；measured 入口再做同样的幂等预置后，每客户端 100 次读，共 400 样本。三轮顺序为 uring→SPDK、SPDK→uring、uring→SPDK；每轮独立服务，warmup 与 measured 使用同一 boot，结果逐字节验证。原始逐请求延迟和逐轮摘要均保留。没有 drop_caches、L2 驱逐或锁频；这是预热应用数据范围上的 O_DIRECT 文件测量，不是冷盘测试。

数据路径分别为：客户端 TCP→共享服务/CRC→io_uring fixed O_DIRECT→ext4/内核 NVMe；客户端 TCP→共享服务/CRC→SPDK poller/AIO file bdev→Linux AIO/O_DIRECT→ext4/内核 NVMe。吞吐是成功 payload/客户端 wall 时间，包含协议与校验；CPU 为完整服务进程所有线程的 /proc delta（含 SPDK poller），采样窗口还包括 barrier/收集开销。P50 为每轮 400 样本的 median，P95 为 nearest-rank，不把三个 P95 再平均。

| 轮/顺序 | 后端 | MiB/s | P50/P95 ms | 服务平均核数 | 客户端 CPU ms | 服务 CPU ms |
|---|---|---|---|---|---|---|
| 1/1 | uring | 2347.705 | 0.800/1.091 | 1.120 | 89.780 | 111.749 |
| 1/2 | spdk | 2501.992 | 0.723/0.955 | 1.866 | 100.281 | 174.635 |
| 2/1 | spdk | 2525.439 | 0.707/0.990 | 1.881 | 100.466 | 174.666 |
| 2/2 | uring | 2410.975 | 0.774/1.072 | 1.162 | 85.565 | 111.525 |
| 3/1 | uring | 2246.030 | 0.834/1.154 | 1.169 | 96.998 | 121.340 |
| 3/2 | spdk | 2534.359 | 0.720/1.001 | 1.857 | 98.295 | 171.203 |

两边各 1200/1200 请求成功、零 payload mismatch。合并原始延迟后：

| 后端 | n | 总体 P50 ms | 总体 P95 ms |
|---|---|---|---|
| uring | 1200 | 0.805 | 1.107 |
| spdk | 1200 | 0.719 | 0.989 |

本次 SPDK AIO 服务吞吐略高，服务 CPU 开销也更高。此结果包含不同引擎的 polling/threading/CRC/协议开销，不能作为 SPDK 直连 NVMe 优于 io_uring 的证据。后续补测已在单独的专用 Samsung 盘同一区域完成 SPDK PCIe/io_uring 只读匹配测试，结果不与本文件服务基线混合。

## CUDA 传输（与完整推理解耦）

`kvf_cuda_bench all`：128 pages × 36 layers，payload 75497472 bytes（72 MiB）；页索引打乱，每个方向/方法预热 3 次、CUDA event 测量 15 次并逐字节核对。`dma` 是一块连续 pinned-host DMA 基线，`segments` 是 4608 次 layer 传输，`vector` 是一次 payload DMA 加 gather/scatter kernel；vector 包含该 kernel，不与裸 DMA 等价。没有主动冷 L2 驱逐，方法按固定顺序运行；单算子数据不能当作完整 Decode/TTFT。

| 方法 | 方向 | P50 ms | P95 ms | P50 对应 GiB/s |
|---|---|---|---|---|
| dma | H2D | 6.465 | 6.661 | 10.875 |
| dma | D2H | 6.325 | 6.913 | 11.117 |
| segments | H2D | 14.005 | 14.303 | 5.021 |
| segments | D2H | 11.899 | 12.179 | 5.909 |
| vector | H2D | 7.012 | 7.702 | 10.028 |
| vector | D2H | 7.042 | 7.793 | 9.984 |

## Soft-RoCE 与 TCP（软件路径单列）

先运行 CPU/CUDA 各 30 次严格回传，payload 每次 262144 bytes，60/60 全字节一致。再运行 `bench_rdma_payload.py`，每种设备/载荷各 30 组成对 TCP/RXE 测量，逐轮交替先后；共 360 样本全部验证，RXE 全部为 RDMA_RSOCKET，禁止 TCP fallback。

这些是合成 KV fixture 的传输，不是 stories15M TTFT。每个样本新建 consumer/连接，预热数 0；source 和目录持续运行，包含真实冷连接获取，不能称为热连接峰值。TRANSFER 时窗覆盖目录查找、连接、source snapshot、CRC、接收、destination commit，排除进程启动与计时后的文件输出；CUDA 经过 host staging，不是 GPUDirect。以下为 µs P50/P95，有效吞吐=payload/P50 transfer。

| 设备 | payload MiB | 传输 | n | P50/P95 µs | 有效 GiB/s |
|---|---|---|---|---|---|
| cpu | 0.250 | TCP | 30 | 1024/1452 | 0.238 |
| cpu | 0.250 | RDMA_RSOCKET | 30 | 3131/3694 | 0.078 |
| cuda | 0.250 | TCP | 30 | 1131/1478 | 0.216 |
| cuda | 0.250 | RDMA_RSOCKET | 30 | 3191/3518 | 0.077 |
| cpu | 4.000 | TCP | 30 | 3762/4703 | 1.038 |
| cpu | 4.000 | RDMA_RSOCKET | 30 | 11760/12857 | 0.332 |
| cuda | 4.000 | TCP | 30 | 3187/4141 | 1.226 |
| cuda | 4.000 | RDMA_RSOCKET | 30 | 11162/12373 | 0.350 |
| cpu | 16.000 | TCP | 30 | 12515/15300 | 1.249 |
| cpu | 16.000 | RDMA_RSOCKET | 30 | 32986/37759 | 0.474 |
| cuda | 16.000 | TCP | 30 | 11140/14211 | 1.403 |
| cuda | 16.000 | RDMA_RSOCKET | 30 | 36249/38554 | 0.431 |

本机 RXE 慢于 TCP，不能声称 RDMA 自动加速本 workload。RXE 经过本机软件协议栈/本地路由，没有双机物理链路；CPU 拷贝和校验仍存在。本轮不把历史 SIW、WSL、物理 HCA 或其他 MTU 的数据混入。

## 复现命令

SRC/BUILD/RUN/WEIGHTS 全部使用绝对路径，BUILD/RUN/WEIGHTS 位于源码仓库外。根权限仅用于任务 RXE setup/cleanup；不需要对真实网卡或磁盘执行变更。

```bash
git clone --branch main https://github.com/sahal-colder/kv-fabric.git "$SRC"
git -C "$SRC" checkout 6cfe03365f42ef1e84021c88867c6b4edc63fc1d
cmake -S "$SRC" -B "$CPU_BUILD" -DCMAKE_BUILD_TYPE=Release
cmake --build "$CPU_BUILD" -j4
ctest --test-dir "$CPU_BUILD" --output-on-failure --output-junit "$RUN/cpu.xml"
cmake -S "$SRC" -B "$BUILD" -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_ARCHITECTURES=89 -DMINIINFER_WITH_CUDA=ON -DNANO_WITH_CUDA=ON -DMINIINFER_WITH_URING=ON -DMINIINFER_WITH_SPDK=ON -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON
cmake --build "$BUILD" -j3
ctest --test-dir "$BUILD" -V --output-junit "$RUN/all.xml"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
# DEVICE 依次 cpu/cuda，每次使用新的结果路径；TIMED_WORKER 的计时增量见下文
python3 "$SRC/tests/nanovllm/test_remote_inference.py" --directory "$BUILD/bin/kvfabricd" --worker "$TIMED_WORKER" --device "$DEVICE" --model "$WEIGHTS/stories15M.bin" --tokenizer "$WEIGHTS/tokenizer.bin" --samples 30 --warmup 2 --benchmark "$RUN/prefix-$DEVICE.csv"
# 普通文件后端：FILE 是新建私有文件；SPDK_JSON 的 AIO bdev NativeFile 指向该文件
# BACKEND=uring 时 TARGET=FILE；BACKEND=spdk 时 TARGET=SPDK_JSON
"$BUILD/bin/kvf-cache-service" --backend "$BACKEND" --target "$TARGET" --bdev NativeFile --no-huge --reactor-mask 0x4 --listen 127.0.0.1:0 --completion-mode threaded --page-bytes 589824 --capacity 134217728 --depth 16 --io-workers 4 --write-workers 1 --lanes 8
# 从 READY 读取 ENDPOINT；round=1/2/3 的 seed=123/124/125，两后端一致
python3 "$SRC/scripts/bench_shared_kv.py" --endpoint "$ENDPOINT" --library "$BUILD/src/integration/libkvf_vllm.so" --out "$RUN/warmup" --clients 4 --requests 20 --batch 1 --read-percent 100 --page-bytes 589824 --transport reuse --seed 123
python3 "$SRC/scripts/bench_shared_kv.py" --endpoint "$ENDPOINT" --library "$BUILD/src/integration/libkvf_vllm.so" --out "$RUN/measured" --clients 4 --requests 100 --batch 1 --read-percent 100 --page-bytes 589824 --transport reuse --seed 123
KVF_CUDA_RAW_CSV="$RUN/cuda-samples.csv" "$BUILD/bin/kvf_cuda_bench" all
sudo bash "$SRC/scripts/perf_softroce_setup.sh" setup
python3 "$SRC/tests/worker/test_rdma_roundtrip.py" --build "$BUILD" --address 198.19.77.1 --rounds 30 --out "$RUN/rxe-strict"
python3 "$SRC/scripts/bench_rdma_payload.py" --build "$BUILD" --address 198.19.77.1 --rounds 30 --out "$RUN/rxe-payload"
sudo bash "$SRC/scripts/perf_softroce_setup.sh" cleanup
```

SPDK_JSON 使用本机已有 AIO 模块；测试配置只有 iobuf 小池 1024/大池64、bdev_io_pool_size=256/cache_size=32 和 `bdev_aio_create(name=NativeFile,filename=私有文件,block_size=4096)`，无 PCIe/NVMe attach。为每轮使用新文件/独立输出目录。warmup、measured 返回的 service boot 必须相同；结束服务后移除自己的测试文件。

KV 就绪 helper 是测试日志增量，不改生产库：复制 `tests/nanovllm/remote_worker.c` 到仓库外，在请求 `uint64_t start=now_ns()` 前清零下面的变量，输出 JSON 多一个 `kv_ready_ns = observed_kv_ready_ns ? observed_kv_ready_ns-start : 0` 字段；其余源码不变。使用该 CMake 目标的同一 flags/link.txt，将测试对象替换为外部对象并加 `-Wl,--wrap=nv_remote_poll`。原 worker 仍可复现 TTFT/跳过 token/输出一致性，但不输出这列。

```c
static uint64_t observed_kv_ready_ns;
int __real_nv_remote_poll(NvEngine *, NvSequence *);
int __wrap_nv_remote_poll(NvEngine *e, NvSequence *s) {
    int rc=__real_nv_remote_poll(e,s);
    if(rc && s->remote_resume_ns) observed_kv_ready_ns=s->remote_resume_ns;
    return rc;
}
```

外部 helper 源码 SHA256：`325d79b6593197a362c95f52ecfe6b20bc3304ac7fa8fd4f37c617389c2218a3`。它直接链接被测 SHA 的未修改生产库；180 次 benchmark 同时核对了其输出和 token 计数。

首次无密码 sudo 创建 RXE 因权限失败，该尝试日志保留；主机 root 授权后 setup、严格传输、payload 对照、cleanup 均完成。没有把初次权限失败计成 CTest 失败，也没有将失败/回退样本混入成功性能统计。所有本次性能阶段退出码为 0。

公开证据：

- [prefix-samples CSV](ubuntu-native-2026-11-30-prefix-samples.csv)
- [shared-file-rounds CSV](ubuntu-native-2026-11-30-shared-file-rounds.csv)
- [shared-file-samples CSV](ubuntu-native-2026-11-30-shared-file-samples.csv)
- [cuda-transfer-samples CSV](ubuntu-native-2026-11-30-cuda-transfer-samples.csv)
- [rxe-samples CSV](ubuntu-native-2026-11-30-rxe-samples.csv)

专用 NVMe 的匹配只读对照已在 [硬件补测](ubuntu-native-2026-11-30-hardware-followup.md) 完成，并补充了单机 RXE 与单 GPU CUDA IPC 分进程实测。单机 vLLM/Qwen 长上下文跨 Worker 生成现已在[请求级补测](ubuntu-native-2026-11-30-serving-metrics.md)验证。双机物理 RoCE/IB、GPUDirect RDMA 和多 GPU 仍未验证；本机无物理 HCA、只枚举到1张GPU且GDR标志为0。

## 请求级指标与项目优势补测

真实模型的TTFT/TTOT/QPS、P50/P95/P99、完整生成正确性及匹配基线见[请求级指标补测](ubuntu-native-2026-11-30-serving-metrics.md)。该页保留适用边界、保存跳过和未获收益的对照；原主报告数据不被覆盖。


后续代码审查、GPU APC混合命中修复与双缓冲加载实测见[性能优化审查](ubuntu-native-2026-11-30-performance-audit.md)。该报告区分旧基线与优化版本，保留正确性失败重现和与native offload的请求级对照。
