**KV-Fabric 单路径架构独立验证报告**

日期：2026-12-01，Australia/Perth（UTC+08:00）。本轮实测支持 TCP 上的单常驻缓存服务路径：vLLM、Nano-VLLM、MiniInfer 均通过本轮新构建的 `kvf-cache-service` 查询、读取、写回 KV 页，发布者退出后仍可复用；未命中和已验证的读取故障可以重算。io_uring 文件路径和 SPDK AIO 文件 bdev 已运行。RDMA、Soft-RoCE、物理跨机 RDMA、SPDK 原生 NVMe 和裸盘路径未测，不能据此宣称全硬件覆盖。

所有结果来自本轮运行，未引用仓库内的历史性能表或原工作目录的测试结果。模型权重使用已有本地文件，但在本轮重新计算哈希、重新加载并执行全部推理。随机小模型 fixture 在本轮重新生成。

新 Linux 工作目录：`/home/wty/kvf-validation-20261201-1300`；新克隆：`/home/wty/kvf-validation-20261201-1300/source`；独立输出：`/home/wty/kvf-validation-20261201-1300/output`。

被测提交始终为 `e38d0f96fde24875066dc17f8cad26b1a3b9ad5e`，detached HEAD。每个受记录命令执行前校验 HEAD；最终 `git status --porcelain` 为空，`git diff --exit-code HEAD` 为 0。未修补被测源码，补充取证脚本均放在输出目录。[最终提交状态](/home/wty/kvf-validation-20261201-1300/output/raw/commit-final.json)、[源码逐文件 SHA-256](/home/wty/kvf-validation-20261201-1300/output/raw/source-files-sha256.csv)、[克隆日志](/home/wty/kvf-validation-20261201-1300/output/logs/clone.log)。

**环境与实际启用路径**

| 项目 | 本轮采集 |
|---|---|
| 系统 | Ubuntu 22.04.5 LTS，原生 Linux 6.8.0-149-generic，x86_64 |
| CPU / RAM | i7-13700H，14 核 / 20 逻辑 CPU，约 16 GiB RAM；CPU governor=powersave |
| GPU | RTX 4060 Laptop，nvidia-smi 总显存 8188 MiB，驱动 615.71.09 |
| 编译 | GCC 11.4.0，CMake 3.22.1，CUDA Toolkit 13.4.92，架构 89，Release |
| vLLM 环境 | `/usr/bin/python3` 3.10.12；vLLM 0.31.0，PyTorch 2.13.0，torch CUDA 13.0，transformers 5.17.0 |
| CTest / audit Python | PATH 中独立 Python 3.12.15，pytest 9.1.1；没有把该环境中缺少 vLLM 当作系统缺少 vLLM |
| 存储库 | liburing 2.9；SPDK 启动日志 v27.01-pre / git 4828014，DPDK 25.11.0，SDK `/opt/spdk` |
| 文件介质 | 本轮新建普通文件，ext4，挂载根分区 `/dev/nvme0n1p6`；底层磁盘 UMIS RPEYJ1T24MKN2QWY |
| 网络 | 所有已完成的共享路径走同机 127.0.0.1 TCP；服务 READY 明确记录 `transport=tcp` |

环境原件在 [environment](/home/wty/kvf-validation-20261201-1300/output/environment)，包括系统、CPU、RAM、GPU、编译器、包版本、挂载、库依赖、两份 CMakeCache 和 GPU 时序采样。没有固定 GPU 时钟或 CPU 频率，本结果是本机该短负载的观测。

| 路径 | 结果 | 实际证据与边界 |
|---|---|---|
| TCP | 已测，通过 | READY、客户端 `active_transport=TCP`、AF_INET/SOCK_STREAM 系统调用、真实 RPC 和页数据核对 |
| io_uring | 已测，通过 | `direct-uring-fixed`；独立跟踪捕获 2215 条 io_uring_enter 调用行及 O_DIRECT 新缓存文件；并非只看编译选项 |
| SPDK | 已测，通过，AIO 文件 bdev | 配置为 `bdev_aio_create`，`--no-huge --no-pci`；STATS=spdk、Worker=shared-spdk；捕获 1446 条 io_submit 调用行 |
| RDMA rsockets | 功能未测；启动探测受环境阻断 | 编译/链接探测成功，但 `/sys/class/infiniband` 为空、无 `/dev/infiniband`；显式 RDMA 启动退出 1：`cache RDMA unavailable: no IB/RoCE devices` |
| 同机 Soft-RoCE | 未测 | 没有配置 rxe/siw 设备，本轮未创建或配置；不把 TCP 算作 RDMA |
| 物理跨机 RDMA | 未测 | 没有适用 HCA、第二台被测主机及跨机链路 |
| SPDK 物理 NVMe / io_uring 裸盘 | 未测 | 没有本轮明确授权的专用可丢弃设备区域；未绑定驱动，未读写裸设备 |

底层文件系统落在物理 NVMe 上，并不等于验证了 SPDK 原生 NVMe bdev。SPDK 跟踪中也出现 io_uring_setup 探测，但没有 io_uring_enter 数据提交；实际 AIO 提交和 bdev 配置用于判定后端。系统调用计数来自额外的正确性运行，不用于性能计时。[跟踪摘要](/home/wty/kvf-validation-20261201-1300/output/raw/transport-backend-trace-summary.json)、[io_uring 原始跟踪](/home/wty/kvf-validation-20261201-1300/output/raw/strace-uring.log)、[SPDK AIO 原始跟踪](/home/wty/kvf-validation-20261201-1300/output/raw/strace-spdk-aio.log)、[RDMA 探测日志](/home/wty/kvf-validation-20261201-1300/output/logs/rdma-service-probe.log)。

**默认部署与测试**

默认构建产物没有 `kvfabricd` 或 legacy peer Worker。完整构建继续保持 `KVF_BUILD_LEGACY_PEER=OFF`，以下部署只启动一个缓存服务端点，没有启动旧目录守护进程：真实 vLLM Connector、Nano-VLLM Worker、MiniInfer CLI 均已用该服务完成读写。这里的“只需 kvf-cache-service”指共享 KV 部署所需的常驻服务；推理 Worker 和模型仍需运行。

存在一个实际配置前提：CMake 字面默认关闭 io_uring 和 SPDK。无后端开关的默认构建虽可编译、通过 17 项基础 CTest，但 `kvf-cache-service --backend uring` 退出 1，日志显示尝试 direct-posix 后被拒绝。使用 README 入口显式添加 `-DMINIINFER_WITH_URING=ON` 后已通过真实服务测试。因此不能声称不带任何构建选项即可运行默认缓存后端。[默认二进制清单](/home/wty/kvf-validation-20261201-1300/output/environment/default-binaries.txt)、[完整 CMake 配置](/home/wty/kvf-validation-20261201-1300/output/environment/CMakeCache-full.txt)、[默认构建后端探测](/home/wty/kvf-validation-20261201-1300/output/logs/default-service-backend-probe.log)。

| 测试集合 | 通过 | 失败 | 跳过 |
|---|---:|---:|---:|
| 字面默认 Release CTest | 17 | 0 | 0 |
| io_uring + SPDK + CUDA + Bridge Release CTest | 49 | 0 | 0 |
| tests/vllm/test_audit.py | 25 | 0 | 0 |

两份 CTest 有重复用例，不合并成“66 个不同测试”。默认构建未注册的可选后端/CUDA 测试属于未配置，不能计为跳过。audit 用例是实际方法回归，不代表真实调度器运行；本轮另有真实 vLLM 进程验证。逐项结果见报告末尾及 [逐项 CSV](/home/wty/kvf-validation-20261201-1300/output/raw/test-results.csv)；完整成功输出也保留在 [默认详细日志](/home/wty/kvf-validation-20261201-1300/output/logs/ctest-default-detail.log) 和 [完整详细日志](/home/wty/kvf-validation-20261201-1300/output/logs/ctest-full-detail.log)，原始 JUnit XML 在 raw 目录。

**发布者退出、页数据、Token ID 与失败重算**

Nano-VLLM 原脚本在 CPU 和 CUDA 分别直接运行通过，另以同一原测试逻辑增加进程与 JSON 输出留存。每个设备路径的冷消费者先退出；发布者独立进程写入 5 个完整页后正常退出；之后新消费者命中并导入 5 页，32-token 目标输入实际只 Prefill 12 token，`remote_prefill_skipped_tokens=20`，本地命中为 0。8 个目标完整页的 SHA-256 与该设备冷计算逐项相同，前 5 页与发布者逐项相同。

目标生成 ID 均为 `[160,109,132,41,93,129,112,223]`。输入和租户不匹配分别零跳过；服务停止后 `remote_prefetch_failures=1`，重算 32 token，输出与冷计算一致。额外直接翻转本轮缓存文件真实 MIFSSD3 页的数据字节：LOOKUP 命中一次，GET 校验失败一次，成功导入页数为 0、实际跳过为 0，重算 32 token，全部 8 页哈希和生成 ID 恢复至冷计算结果，服务 CRC 失败计数增量为 1。

Nano 的每页有效 FP32 KV 为 1024 字节，服务线格式按 4096 字节对齐。成功复用 5 页时 `remote_import_bytes=5120`、`received_bytes=20480`；二者含义不同。[逐请求 Nano CSV](/home/wty/kvf-validation-20261201-1300/output/raw/nano-inference.csv)、[逐页 SHA-256 CSV](/home/wty/kvf-validation-20261201-1300/output/raw/nano-page-hashes.csv)、[CPU 原始进程记录](/home/wty/kvf-validation-20261201-1300/output/raw/nano-cpu/transcript.jsonl)、[CUDA 原始进程记录](/home/wty/kvf-validation-20261201-1300/output/raw/nano-cuda/transcript.jsonl)、[CPU 坏页完整结果](/home/wty/kvf-validation-20261201-1300/output/raw/nano-cpu/corruption.json)、[CUDA 坏页完整结果](/home/wty/kvf-validation-20261201-1300/output/raw/nano-cuda/corruption.json)。

MiniInfer 与 Nano-VLLM 另外在两个后端各运行一次双向 CLI 复用：Nano 发布后退出 → MiniInfer 消费，以及 MiniInfer 发布后退出 → Nano 消费，共 4 个跨进程方向/后端组合。每次消费均由服务真实读取 5 页、实际跳过 20 token、Prefill 12 token；输出 ID 与 MiniInfer 冷计算相同。不同租户和停止服务后，MiniInfer 均回到 32-token Prefill。MiniInfer 本轮验证为 CPU；CUDA MiniInfer CLI 未单独测量。[命令、标准输出、计数和结果](/home/wty/kvf-validation-20261201-1300/output/raw/miniinfer-cross/results.json)。

原始 `scripts/test_shared_kv_concurrent.py` 在本轮重新生成的两层 Llama fixture 上通过：两个真实 vLLM 模型服务器同时存活，请求区间实际重叠。发布者退出后消费者保持运行、继续命中；消费者两次合计 external_kv_transfer=1024、local_compute=2、local_cache_hit=0，即每个 513-token 输入实际复用 512 token。服务共写入 32 页；总读取 96 页包含并发发布者的一次共享命中及两次消费者命中。生成 ID 均为 `[9,362,335,336,392,429,498,484]`。这是并发正确性 fixture，不作为预训练模型性能样本。[原脚本完整结果](/home/wty/kvf-validation-20261201-1300/output/raw/concurrent/test/validation.json)。

补充真实 vLLM 校验：发布 GPU KV 的 32 页分别计算 SHA-256，与服务文件的 32 页载荷匹配；消费者每次导入对照 GPU 张量，成功检查 32 页 × 2 层=64 个层块。fixture 实际客户端页为 8192 字节，服务允许的最大页为 16384 字节。坏页翻转后实际产生 `load_failure: checksum mismatch` 并重算；独立租户未命中、服务停止后也重算，全部输出 ID 等于冷参考。消费者三次请求的计数为 local_compute=1027、external_kv_transfer=512、local_cache_hit=0，与成功命中的 1-token 计算以及两次各 513-token 重算一致。[逐页源数据哈希](/home/wty/kvf-validation-20261201-1300/output/raw/vllm-faults/kv-page-hashes.csv)、[结果与事件](/home/wty/kvf-validation-20261201-1300/output/raw/vllm-faults/results.json)、[计数核对](/home/wty/kvf-validation-20261201-1300/output/raw/vllm-faults/integrity.json)。

**相同负载的三路径性能实测**

预训练模型：本地 Qwen2.5-3B-Instruct，BF16；两份权重合计 6,171,926,992 字节。checkpoint_id=`c39d6e3776b260a2667fcabfc8ff0e814e9014e1ba6e2e33cc92538d9196c28b`，由本轮资产哈希清单派生。两个后端的模型资产、输入和输出一致性均独立核对；每个 prompt 在 2 后端 × 3 路径共 6 次测量中生成的 8 个 ID 全部相同，共 180 个计时请求、30 个不同输入。

每个请求输入 513 个显式 token ID，其中 256 token 为共有前缀，输出 8 token，temperature=0、ignore_eos、seed=123。并发固定 1；GPU KV 内存固定 64 MiB；服务缓存文件容量固定 512 MiB，903 个最大记录槽。full/local 两模式也保留同样容量的同一服务，但不使用它。故对比保持相同 GPU 分配与共享容量上限，并不表示两种缓存介质实际占用的字节相同。

服务深度 8、8 个 I/O worker、4 个写 worker、完成模式统一 threaded、TCP。vLLM block=16、max_model_len=544、max_num_batched_tokens=2048、max_num_seqs=1，enforce_eager，VLLM_BATCH_INVARIANT=1，OMP_NUM_THREADS=2。每个服务端路径独立启动 GPU Worker、3 次不计时预热；本地 APC 先在同一 Worker 内预置前缀，共享模式由已退出的独立发布者预置。两轮顺序分别 full→local→shared、shared→local→full，各路径每轮 15 个不同输入，总 n=30。后端分组顺序仍固定为 io_uring 后 SPDK，不能据此做普适的设备优劣排名。

命中来源用 vLLM prompt_tokens_by_source_total 增量验证，另以 Connector 事件和服务计数交叉核对：full 每请求实际计算 513；local 为 GPU 本地命中 256、计算 257；shared 为外部导入 256、计算 257、本地命中 0。每组共享测量读取 480 页、实际新写 480 页。每个 Qwen 页为 589824 字节，因此每请求读取和写回各 9 MiB，每组各 270 MiB；读写量表述为页载荷，未混入页头、网络帧或推定物理设备字节数。每请求写回实际来自服务新写计数，未将重复 PUT 当新写。

TTFT 从发出 HTTP 请求前开始，到收到第一个 SSE token 为止；吞吐为计时的连续顺序 HTTP 请求窗口内完成请求数/墙钟秒。进程启动、模型加载、前缀预置、预热和末尾等待后台发布排空不计时；测量窗口中的后台发布与请求重叠。每请求原始时钟、ID、输出 chunk 和源数据见 JSONL/CSV，服务前后快照与排空结果见各 burst.json。

| 后端 | 路径 | n | TTFT P50 ms | TTFT P95 ms | 请求/s | 每请求读/新写 MiB |
|---|---|---:|---:|---:|---:|---:|
| uring | 完整 Prefill | 30 | 166.36 | 167.75 | 2.237 | 0 / 0 |
| uring | 本地 GPU 前缀命中 | 30 | 100.19 | 102.84 | 2.607 | 0 / 0 |
| uring | 共享缓存命中 | 30 | 115.35 | 119.87 | 2.526 | 9 / 9 |
| spdk | 完整 Prefill | 30 | 166.91 | 168.28 | 2.226 | 0 / 0 |
| spdk | 本地 GPU 前缀命中 | 30 | 101.01 | 102.44 | 2.594 | 0 / 0 |
| spdk | 共享缓存命中 | 30 | 117.95 | 120.31 | 2.507 | 9 / 9 |

这些样本显示两种文件后端的共享命中均减少了该负载的 TTFT，本地 GPU 命中更快。结论仅适用于本轮固定模型、513/8-token、并发 1 的负载；没有进行并发扩展、长上下文或物理 RDMA/NVMe 性能验证。

[180 条性能请求 CSV](/home/wty/kvf-validation-20261201-1300/output/raw/performance-requests.csv)、[6 组汇总 CSV](/home/wty/kvf-validation-20261201-1300/output/raw/performance-summary.csv)、[跨模式和后端的 ID 一致性](/home/wty/kvf-validation-20261201-1300/output/raw/performance-integrity.json)。两个后端原始输入、模型 SHA-256、服务日志、逐请求 JSONL、Prometheus 原文、Connector 事件及服务快照分别在 [io_uring 原始目录](/home/wty/kvf-validation-20261201-1300/output/raw/benchmark-qwen-uring)、[SPDK AIO 原始目录](/home/wty/kvf-validation-20261201-1300/output/raw/benchmark-qwen-spdk)。

**失败、限制与最小复现**

| 事项 | 本轮观测与分类 | 保留物 |
|---|---|---|
| RDMA 启动退出 1 | 环境限制：无 IB/RoCE 设备；没有回退成 TCP 后宣称 RDMA 通过 | logs/rdma-service-probe.log，environment/rdma-probe.txt |
| 字面默认构建 uring 服务退出 1 | 配置问题：没有编译 URING 后端；显式启用后的服务与全部适用测试通过 | logs/default-service-backend-probe.log；两份 CMakeCache |
| Nano 补充脚本初次断言失败 | 取证脚本把查询命中误当成功导入；实际 CRC 失败时 lookup_hits=1，hit_pages=0、skip=0，重算正确。修正脚本后 CPU/CUDA 通过 | logs/nano-evidence-cpu.log；raw/nano-cpu-initial；repro/nano_evidence_initial.py；最小复现 check_initial_assumptions.py nano-import-counter |
| vLLM 页导出初次断言失败 | 取证配置把服务最大页 16384 当客户端实际页 8192；按导出 spec 的 layers×layer_bytes 修正，32 页与服务载荷、GPU 导入均通过 | logs/vllm-faults.log；raw/vllm-faults-initial；repro/vllm_faults_initial.py；最小复现 check_initial_assumptions.py vllm-page-geometry |
| 额外 CPU/CUDA 冷页精确相等断言失败 | 本轮观测：8 个页哈希 0/8 相同，生成 ID 相同。每一设备内的共享结果与冷结果仍为 8/8 精确相同。跨 CPU/CUDA 字节一致性没有成立，不能把同设备结果外推到跨设备；本轮未定位数值差异原因或验证混合设备复用 | logs/supplemental-cross-device-exact.log；raw/nano-cross-device.json；repro/check_cross_device_exact.py |
| SPDK 测试 ERROR / feature probe EINVAL | 原 CTest 含主动截短 AIO 文件、故障注入和可选能力探测；返回值断言通过，49/49 全部通过。保留完整日志中的错误信息，不将这些注入错误计为未处理失败 | logs/ctest-full-detail.log；raw/strace-*.log |
| vLLM 退出时 semaphore warning | 正常退出日志中出现 Python resource_tracker 警告，测试进程退出 0；本轮未单独定位该非致命警告 | 各原始 vllm.log |

原项目适用测试和已修正的必要取证均通过，本轮未复现阻断单路径 TCP 文件缓存功能的代码失败。仍有上述未验证硬件与跨设备数值边界；这不是全平台无缺陷证明。故障注入只修改新输出目录的可丢弃缓存文件。

**复现与数据导航**

精确命令、工作目录、UTC 开始时间、耗时、PID、退出码和日志绝对路径逐条保留在 [commands.jsonl](/home/wty/kvf-validation-20261201-1300/output/commands.jsonl)。构建保留在 `/home/wty/kvf-validation-20261201-1300/build-default` 和 `/home/wty/kvf-validation-20261201-1300/build-full`；全部自定义脚本在 [repro](/home/wty/kvf-validation-20261201-1300/output/repro)。

在有相同依赖的本机，可用下面的入口在另一个不存在的新目录重跑（脚本只创建普通缓存文件）：

```bash
bash /home/wty/kvf-validation-20261201-1300/output/repro/reproduce.sh \
  /home/wty/kvf-validation-reproduction-new \
  /home/wty/Infra/.kvfabric-local/native-linux-final/20261125T153218+0800/models/Qwen2.5-3B-Instruct
```

该入口重新克隆并检出同一提交，重建两种配置，运行 CTest、audit、两个指定脚本及补充实验，保存新的 CSV/日志。不会自动安装依赖、创建 RDMA 设备、改变权限或访问裸盘。所有 GPU 工作负载顺序运行。补充断言失败的最小复现读取本轮留存原件；无需重新破坏缓存文件。

**逐项测试结果**

| 集合 | 用例 | 状态 | 秒 |
|---|---|---|---:|
| ctest-default | `kvf_protocol` | PASS | 0.0391 |
| ctest-default | `kvf_directory` | PASS | 0.6797 |
| ctest-default | `pool` | PASS | 0.3022 |
| ctest-default | `graph` | PASS | 0.0009 |
| ctest-default | `tiered` | PASS | 0.0015 |
| ctest-default | `kv_cache` | PASS | 0.0013 |
| ctest-default | `paged_kv` | PASS | 0.0009 |
| ctest-default | `gpu_mock` | PASS | 0.0008 |
| ctest-default | `allocator_faults` | PASS | 0.0008 |
| ctest-default | `device_boundaries_cpu` | PASS | 0.0022 |
| ctest-default | `storage_audit` | PASS | 0.0124 |
| ctest-default | `migration_parallel` | PASS | 0.0063 |
| ctest-default | `migration_direct_backpressure` | PASS | 0.1416 |
| ctest-default | `direct_io_cpu` | PASS | 0.0050 |
| ctest-default | `nano_tcp_inference_reactor` | PASS | 0.0586 |
| ctest-default | `nano_tcp_inference_ntyco` | PASS | 0.5463 |
| ctest-default | `nano_tcp_inference_proactor` | PASS | 0.0563 |
| ctest-full | `kvf_protocol` | PASS | 0.0428 |
| ctest-full | `kvf_directory` | PASS | 0.6835 |
| ctest-full | `shared_cache_uring` | PASS | 0.3869 |
| ctest-full | `shared_cache_uring_event` | PASS | 0.3837 |
| ctest-full | `shared_cache_spdk` | PASS | 0.7661 |
| ctest-full | `shared_cache_spdk_threaded` | PASS | 0.7357 |
| ctest-full | `pool` | PASS | 0.3022 |
| ctest-full | `graph` | PASS | 0.0143 |
| ctest-full | `tiered` | PASS | 0.0134 |
| ctest-full | `kv_cache` | PASS | 0.0090 |
| ctest-full | `paged_kv` | PASS | 0.0093 |
| ctest-full | `gpu_mock` | PASS | 2.1625 |
| ctest-full | `allocator_faults` | PASS | 0.0136 |
| ctest-full | `device_boundaries_cpu` | PASS | 0.0123 |
| ctest-full | `device_boundaries_cuda` | PASS | 0.1862 |
| ctest-full | `storage_audit` | PASS | 0.0181 |
| ctest-full | `storage_retirement_cuda` | PASS | 0.1942 |
| ctest-full | `spdk_lifecycle` | PASS | 0.0943 |
| ctest-full | `spdk_init_failure` | PASS | 0.0845 |
| ctest-full | `uring_faults` | PASS | 0.0249 |
| ctest-full | `spdk_faults` | PASS | 0.0932 |
| ctest-full | `spdk_async_qd1` | PASS | 0.0876 |
| ctest-full | `spdk_async_qd4` | PASS | 0.0932 |
| ctest-full | `spdk_async_qd8` | PASS | 0.0936 |
| ctest-full | `spdk_async_qd16` | PASS | 0.0918 |
| ctest-full | `spdk_async_qd32` | PASS | 0.0904 |
| ctest-full | `spdk_async_qd64` | PASS | 0.0898 |
| ctest-full | `spdk_async_qd128` | PASS | 0.0923 |
| ctest-full | `uring_async_qd1` | PASS | 0.0272 |
| ctest-full | `uring_async_qd4` | PASS | 0.0180 |
| ctest-full | `uring_async_qd8` | PASS | 0.0152 |
| ctest-full | `uring_async_qd16` | PASS | 0.0158 |
| ctest-full | `uring_async_qd32` | PASS | 0.0162 |
| ctest-full | `uring_async_qd64` | PASS | 0.0146 |
| ctest-full | `uring_async_qd128` | PASS | 0.0191 |
| ctest-full | `uring_sqpoll_qd1` | PASS | 0.0229 |
| ctest-full | `uring_sqpoll_qd32` | PASS | 0.0197 |
| ctest-full | `uring_sqpoll_qd128` | PASS | 0.0182 |
| ctest-full | `migration_parallel` | PASS | 0.0200 |
| ctest-full | `migration_direct_backpressure` | PASS | 0.1714 |
| ctest-full | `migration_spdk` | PASS | 0.0949 |
| ctest-full | `migration_spdk_strict` | PASS | 0.0968 |
| ctest-full | `direct_io_cpu` | PASS | 0.0175 |
| ctest-full | `direct_io_cuda` | PASS | 0.1787 |
| ctest-full | `nano_tcp_inference_reactor` | PASS | 1.1562 |
| ctest-full | `nano_tcp_inference_ntyco` | PASS | 1.6661 |
| ctest-full | `nano_tcp_inference_proactor` | PASS | 1.2938 |
| ctest-full | `nano_shared_inference_cpu` | PASS | 0.2077 |
| ctest-full | `nano_shared_inference_cuda` | PASS | 1.2700 |
| pytest-audit | `test_metrics_concurrent` | PASS | 0.0530 |
| pytest-audit | `test_partial_blocks[5-2-27]` | PASS | 0.0060 |
| pytest-audit | `test_partial_blocks[16-2-32]` | PASS | 0.0060 |
| pytest-audit | `test_partial_blocks[5-0-0]` | PASS | 0.0060 |
| pytest-audit | `test_partial_blocks[31-1-1]` | PASS | 0.0060 |
| pytest-audit | `test_gpu_prefix_hit_uses_scheduler_position[16-2]` | PASS | 0.0060 |
| pytest-audit | `test_gpu_prefix_hit_uses_scheduler_position[31-1]` | PASS | 0.0060 |
| pytest-audit | `test_gpu_prefix_hit_uses_scheduler_position[4096-256]` | PASS | 0.0060 |
| pytest-audit | `test_gpu_prefix_hit_uses_scheduler_position[5424-173]` | PASS | 0.0060 |
| pytest-audit | `test_lookup_future_exception[error0]` | PASS | 0.0100 |
| pytest-audit | `test_lookup_future_exception[error1]` | PASS | 0.0060 |
| pytest-audit | `test_missing_prior` | PASS | 0.0050 |
| pytest-audit | `test_receive_future_exception` | PASS | 0.0050 |
| pytest-audit | `test_background_publish_exception_reported` | PASS | 0.0060 |
| pytest-audit | `test_legacy_save_prefix_limit[0-3-expected0]` | PASS | 0.0060 |
| pytest-audit | `test_legacy_save_prefix_limit[2-3-expected1]` | PASS | 0.0050 |
| pytest-audit | `test_legacy_save_prefix_limit[3-3-expected2]` | PASS | 0.0050 |
| pytest-audit | `test_legacy_save_prefix_limit[4-3-expected3]` | PASS | 0.0050 |
| pytest-audit | `test_legacy_save_prefix_limit[0-0-expected4]` | PASS | 0.0050 |
| pytest-audit | `test_pipeline_overlaps_and_drains` | PASS | 0.0060 |
| pytest-audit | `test_pipeline_failure_drains_previous_copies[status]` | PASS | 0.0110 |
| pytest-audit | `test_pipeline_failure_drains_previous_copies[fetch_exception]` | PASS | 0.0050 |
| pytest-audit | `test_pipeline_failure_drains_previous_copies[enqueue_exception]` | PASS | 0.0050 |
| pytest-audit | `test_pipeline_chunks_shared_rpc_with_correct_offsets` | PASS | 0.0050 |
| pytest-audit | `test_pipeline_timeout_still_drains` | PASS | 0.0080 |
