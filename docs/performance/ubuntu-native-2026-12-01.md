# KV-Fabric 原生 Ubuntu 实测复核（2026-12-01）

实际测试日期为 2026-11-30 与 2026-12-01，Australia/Perth。被测 GitHub main 完整 SHA：`1bd3981af0ce31f9d45641e4b234760ddfdc8ae4`。报告提交与被测 SHA 分开记录。本报告仅采用这次执行所得数据，不引用仓库已有报告的性能数字。

原 Infra remote 正确，但分支有大量修改；旧 Infer remote 指向 MiniInfer，nanovllm remote/分支也不同。所有原工作保留，本次独立 clone/main，测试前干净，生产源码未改。构建、权重、原始日志、逐轮CSV/JSON、探针源码/二进制和磁盘参考快照全部位于仓库外 `/home/wty/native-validation/2026-11-30/`。本目录仅新增报告与脱敏CSV，未上传权重、PID、原始盘内容或profiler二进制。

## 主机与实际后端

Ubuntu 22.04.5 LTS，Linux `6.8.0-149-generic` x86_64，`systemd-detect-virt=none`；i7-13700H，14核/20线程，约15.35GiB RAM。RTX4060 Laptop 8188MiB，CC8.9；Driver615.71.09，NVCC13.4.92；GCC11.4、CMake3.22.1、Python3.12.15。OpenBLAS启用，CPU子进程 `OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1`，未开OpenMP。GPU未锁频，作业串行。

挂载文件系统位于 UMIS RPEYJ1T24MKN2QWY 953.9GiB NVMe，`/dev/nvme0n1p6` ext4，`rw,relatime,errors=remount-ro`。所有文件实验只创建任务私有临时文件，系统盘保持内核驱动，未解绑/格式化/裸写。liburing2.9，满足>=2.3；实际文件路径 `direct-uring-fixed`，服务拒绝静默回退。SPDK日志为v27.01-pre/git4828014，DPDK25.11.0；pkg-config模块ABI号不是SPDK发布版本。

SPDK功能覆盖Malloc bdev与AIO file bdev；共享服务性能为 SPDK bdev_aio→Linux AIO→ext4→内核NVMe，与io_uring使用同一UMIS临时文件。另发现 Samsung MZVLQ512HALU 专用NVMe（PCIe0000:07:00.0）由已有 `kvfabric-spdk-samsung.service` 分配并绑定vfio-pci，因此不显示在lsblk；本次单独完成其只读PCIe SPDK路径。

rsockets SDK可编译/链接，但本次无物理HCA，也无活动RXE/siw设备。网络性能实际是同机TCP loopback；故障注入测试中的RDMA→TCP告警不等于成功的RDMA性能测试。无密码sudo不可用，未切换Samsung驱动，也未新增软件RDMA设备。

## 构建与正确性

| 构建/入口 | 通过 | 失败 | 跳过 |
|---|---:|---:|---:|
| CPU Release CTest | 23 | 0 | 0 |
| CUDA + io_uring + SPDK Release CTest | 55 | 0 | 0 |

CPU包含跨Worker前缀推理、remote_e2e_cpu、remote_restart、Reactor/Proactor/NtyCo。完整后端包括CUDA边界/存储退休/direct I/O、remote_e2e_cuda、nano_remote_inference_cuda，io_uring普通QD1/4/8/16/32/64/128、SQPOLL QD1/32/128、故障测试，SPDK Malloc异步/生命周期及AIO共享服务。以逐项CTest日志为准；均未跳过。两个构建均Release、`-j4`，CUDA架构89。

## 训练模型跨 Worker 前缀复用

固定 TinyStories15M legacy FP32 checkpoint，SHA256 `cd590644d963867a2b6e5a1107f51fad663c41d79c149fbecbbb1f95fa81f49a`；tokenizer SHA256 `50a52ef822ee9e83de5ce9d0be0a025a773d019437f58b5ff9dcafb063ece361`。模型6层/d288/FFN768/H6/KV6。每请求B1，输入24token、输出8token，temperature0.7/top_p0.95/seed1234/ignore_eos=1，CUDA前向固定使用已捕获Graph（cold/local/remote一致，本实验不对比Graph开关）。目标为 `("The quick brown fox ") * 4 + "jumps high"`，发布者末尾为walks away。

每个消费者为独立新进程，先用不同prompt预热4请求；local模式额外预填同前缀。3轮，每轮24组cold/local/remote，并逐组旋转模式先后；CPU/GPU轮次顺序也交替。目录与发布者Worker在该轮所有消费者重启期间持续运行，前缀保存在发布者内存/显存；这不是缓存服务重启后的持久化保证，也不是多GPU。所有模式输出8个token ID完全一致，remote精确跳过20/24个Prefill token、实际计算4个，接收276480bytes。

TTFT在C Worker内从tokenize/入队前到首token采样完成，含查找/传输/导入/剩余Prefill与采样；排除模型和进程启动、Python IPC与JSON输出。Decode tokens/s为后续7token除以首token后至请求完成的时间，排除最终remote flush；不是HTTP端到端服务吞吐。无显式L2驱逐，属于模型已加载、每消费者4请求预热的条件。

| 设备 | 轮 | 完整Prefill TTFT P50/P95 ms | local P50/P95 ms | 跨Worker P50/P95 ms |
|---|---:|---:|---:|---:|
| cpu | 1 | 100.879/154.984 | 19.176/24.410 | 20.411/29.617 |
| cpu | 2 | 102.740/158.792 | 20.133/28.080 | 21.368/30.031 |
| cpu | 3 | 98.723/113.367 | 19.332/23.832 | 20.906/30.115 |
| cuda | 1 | 12.615/13.491 | 4.489/4.679 | 5.675/6.058 |
| cuda | 2 | 12.559/13.479 | 4.400/4.619 | 5.591/6.057 |
| cuda | 3 | 12.556/13.553 | 4.433/4.812 | 5.742/7.202 |

GPU的remote P95较完整Prefill三轮分别降低55.10%/55.06%/46.86%左右；remote比本地前缀复用更慢，不能混淆对照。只适用于上述小模型、24-token输入与同机TCP，不能外推为Qwen或长上下文服务收益。

### KV就绪时间与传输口径

上游原始CSV只有阶段耗时，没有复用KV就绪的绝对时刻。本次在仓库外制作仅遥测的探针：在engine即将清零已有 `s->remote_resume_ns` 前保存该值，C测试Worker输出其减去已有request-start的差。其余引擎/存储库使用同一被测SHA构建；生产仓库不改。补充CPU/CUDA各24组cold/local/remote，token ID与主矩阵一致；这部分与三轮未插桩TTFT分开。

| 设备 | prefix KV就绪 P50/P95 ms | 样本 |
|---|---:|---:|
| cpu | 1.532/1.831 | 24 |
| cuda | 1.571/1.838 | 24 |

该时刻是复用的20-token前缀在消费者可继续计算的时刻，含tokenize/目录/网络/CRC/Host staging/CUDA上传与commit；后续4-token Prefill尚未完成。探针diff、完整编译/链接命令及源码/二进制hash在 `builds/kvf-ready-probe/`。

| 设备/轮 | payload ÷ net_recv时间 P50/P95 MiB/s | 逐页传输延迟P50/P95 µs |
|---|---:|---:|
| cpu/1 | 797.18/1073.96 | 19.767/28.511 |
| cpu/2 | 742.20/1203.78 | 21.958/32.956 |
| cpu/3 | 601.67/1188.44 | 22.719/32.526 |
| cuda/1 | 719.40/1129.05 | 21.079/30.994 |
| cuda/2 | 733.00/1033.46 | 24.878/37.674 |
| cuda/3 | 771.60/1133.07 | 23.856/35.048 |

上述带宽是导出net_recv阶段的逻辑payload率，受RPC/接收等待计时边界约束，不是物理NIC线速。逐页时间是上游remote_transfer_samples；不能把逐页耗时之和称为请求到KV就绪墙钟。

## 共享服务：同盘文件 SPDK AIO / io_uring

同一新建文件、有效容量266076160bytes（448个593920-byte记录）；payload页589824bytes，4页/请求=2.25MiB，4客户端进程，100%GET、各100请求，seed=720/721/722。双方depth8、4 I/O workers、1 write worker、queue32、threaded completion，SPDK reactor CPU2、no-huge/no-pci；io_uring工作线程未绑核，所以这不是完全对称的CPU调度实验。

每侧每轮先填64页，再用各客户端10请求预热；正式400请求，每轮交替backend先后（uring→spdk、spdk→uring、uring→spdk）。同一服务boot在预热/正式及客户端重启间不变，按字节校验全部成功GET。数据文件会被服务初始化，只有任务私有文件受影响。两侧均绕过OS Page Cache数据路径；设备缓存未清理。配置depth8不代表实测始终有8个在途请求，服务端RPC/CRC/拷贝也计入。

| 轮 | 后端 | P50/P95 ms | MiB/s | 服务平均CPU核数 | 客户端CPU ms |
|---|---|---:|---:|---:|---:|
| 1 | uring | 3.630/4.480 | 1962.93 | 1.154 | 662.03 |
| 1 | spdk | 3.444/4.458 | 1963.62 | 1.856 | 764.24 |
| 2 | uring | 3.646/4.357 | 1929.70 | 1.109 | 617.13 |
| 2 | spdk | 3.386/4.540 | 1941.59 | 1.881 | 763.49 |
| 3 | uring | 3.623/4.329 | 1951.22 | 1.113 | 631.88 |
| 3 | spdk | 3.323/4.192 | 2013.07 | 1.820 | 728.49 |

2400/2400正式GET成功，校验共5,662,310,400bytes；失败/CRC/miss均为0。两侧约1.9–2.0GiB/s服务吞吐，SPDK AIO的服务CPU更高，未呈现一致P95优势。服务CPU口径包括整个独立服务进程及SPDK poller，barrier前后stats窗口也含少量结果收集开销；不等于整机CPU。不能把AIO file bdev称作直连NVMe。

标准 `run_kvf_benchmark.sh` 亦已完成5种大小×4种并发×short/pooled、CPU/CUDA及buffered/direct SSD矩阵。每cell预热4次/客户端，3轮×16样本/客户端，保留360行round摘要及仓库外逐请求样本。TCP两层传输；SSD指标是写入+读回+校验的往返，字节分子计双向，不能当作纯读取吞吐。见standard-summary CSV。

## 专用Samsung：SPDK PCIe只读验证

核对已有专用服务、PCI地址、VFIO group16权限、无占用及空闲hugepages后，使用现有明确记录的 `[1073741824,1207959552)` 128MiB区域。独立探针由仓库内历史报告公开的只读源码重新编译，本次重新实测，不复用历史数值。SPDK bdev descriptor以read-only打开，源码无bdev write/pwrite/io_uring write；不切驱动、不写盘、不修改原内容。前后完整区域读取hash一致。

128KiB随机对齐读取，seed20261130；QD1/32，每cell预热1秒、正式3秒、3轮，第二轮反转QD顺序。CPU2单reactor，VFIO/IOMMU、VA IOVA、2MiB hugepages；无文件系统。初始化、参考快照加载、最终DMA校验均在计时外。最后QD个buffer逐字节对照本次完整快照，所有I/O完成数/实际max_inflight检查通过。

| 轮 | QD | MiB/s | P50/P95 µs桶 | 进程平均CPU核数 | 完成读取 |
|---|---:|---:|---:|---:|---:|
| r1 | 1 | 832.83 | 149/151 | 1.0000 | 19988 |
| r1 | 32 | 2239.82 | 1779/1940 | 1.0000 | 53787 |
| r2 | 1 | 832.91 | 149/151 | 0.9999 | 19990 |
| r2 | 32 | 2242.57 | 1776/1935 | 0.9999 | 53853 |
| r3 | 1 | 833.17 | 149/151 | 1.0000 | 19997 |
| r3 | 32 | 2240.42 | 1776/1936 | 0.9999 | 53801 |

直方图1µs桶、上限100000µs，P95由本次原始histogram重算，均未截断。最后一轮QD32有2次>=100000µs的overflow，原样计入直方图和总完成数；无法从当前桶精确还原这两次的最大尾部，不删样本也不把overflow当作精确100ms。区域当前全零，未做预填满/写稳态，不能解释为实际KV内容或全盘稳态上限。前后SHA256均 `254bcc3fc4f27172636df4bf32de9f107f620d559b20d760197e452b97453917`；读完驱动仍vfio-pci、既有服务保持active。

同一Samsung的io_uring未测：它需要切回内核nvme驱动，而当前无无密码sudo。没有用UMIS文件结果冒充Samsung同盘对照。软件RDMA、双机物理RDMA、GPUDirect RDMA、多GPU均未在这次运行验证。

## 失败、中断与恢复

1. 标准脚本首次退出1：Worker先写active_transport再写READY，原ready函数只看首行。保留失败scratch；仓库外副本改为扫描日志所有行找READY，测量主体不变，重跑退出0。
2. SPDK AIO首次两次初始化返回invalid argument：先跑uring后，256MiB私有文件被取整截到267857920bytes，SPDK仍申请268435456bytes。统一成448完整记录、266076160bytes后，双方三轮全部成功；不是改设备/放宽正确性检查。
3. 2026-11-30 23:48主机有序关机，12-01 09:47重启（wtmp及kernel journal）。uring旧r2正式阶段没有result.json，标为中断并排除，原始文件保留；不推断为基准导致崩溃。CPU/GPU主前缀三轮已在关机前完整落盘，重启后同kernel/driver下完成共享v2、标准恢复、KV就绪探针和Samsung只读。

## 复现

```bash
git clone https://github.com/sahal-colder/kv-fabric.git kv-fabric
cd kv-fabric && git checkout 1bd3981af0ce31f9d45641e4b234760ddfdc8ae4
W=/absolute/path/outside/repositories
cmake -S . -B "$W/cpu" -DCMAKE_BUILD_TYPE=Release
cmake --build "$W/cpu" -j4 && ctest --test-dir "$W/cpu" --output-on-failure
cmake -S . -B "$W/all" -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_ARCHITECTURES=89 -DMINIINFER_WITH_CUDA=ON -DNANO_WITH_CUDA=ON -DMINIINFER_WITH_URING=ON -DMINIINFER_WITH_SPDK=ON -DMINIINFER_WITH_RDMA=AUTO -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON
cmake --build "$W/all" -j4 && ctest --test-dir "$W/all" --output-on-failure
# 模型与tokenizer按上述SHA校验；每轮新CSV，round2/3使用sample-offset 24/48
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 tests/nanovllm/test_remote_inference.py --directory "$W/all/bin/kvfabricd" --worker "$W/all/bin/test_nano_remote_worker" --device cuda --benchmark "$W/prefix-cuda-r1.csv" --samples 24 --warmup 4 --model "$W/stories15M.bin" --tokenizer "$W/tokenizer.bin"
# 共享服务按上文参数启动，SPDK target为新私有文件的bdev_aio JSON；正式前先运行requests=10预热
python3 scripts/bench_shared_kv.py --endpoint 127.0.0.1:PORT --library "$W/all/src/integration/libkvf_vllm.so" --page-bytes 589824 --clients 4 --batch 4 --read-percent 100 --seed 720 --requests 100 --out "$W/shared-r1"
```

完整本机driver、每条命令/时间/退出码、ready-only脚本补丁、SPDK JSON、只读源码/编译链接、遥测探针diff和原始histogram在仓库外归档。CSV：

- [ubuntu-native-2026-12-01-prefix-samples.csv](ubuntu-native-2026-12-01-prefix-samples.csv)
- [ubuntu-native-2026-12-01-shared-summary.csv](ubuntu-native-2026-12-01-shared-summary.csv)
- [ubuntu-native-2026-12-01-shared-samples.csv](ubuntu-native-2026-12-01-shared-samples.csv)
- [ubuntu-native-2026-12-01-standard-summary.csv](ubuntu-native-2026-12-01-standard-summary.csv)
- [ubuntu-native-2026-12-01-physical-readonly.csv](ubuntu-native-2026-12-01-physical-readonly.csv)

适用结论：本机小模型的跨进程前缀复用能实际减少Prefill并降低TTFT；同盘文件服务中SPDK AIO没有一致的尾延迟优势；Samsung的SPDK只读路径已验证，但尚无本次同盘io_uring对照。vLLM FS独立微基准与真实promotion/TTFT是另一层实验，不能由这些结果替代。
