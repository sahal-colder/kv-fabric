#!/usr/bin/env python3
import csv,json,pathlib
ROOT=pathlib.Path(__file__).resolve().parents[1]
def data(p):return json.loads((ROOT/p).read_text())
integrity=data('raw/integrity.json');assert integrity['performance_requests']==360 and integrity['all_output_ids_equal']
proof=data('raw/transport-probe/result.json');audit=data('raw/rsocket-audit-summary.json');vllm=data('raw/vllm-faults/integrity.json')
summary=list(csv.DictReader((ROOT/'raw/performance-summary.csv').open()));tests=list(csv.DictReader((ROOT/'raw/test-results.csv').open()))
text=f'''**KV-Fabric RDMA 补测报告 · 2026-12-01**

本轮已经完成 RDMA rsockets 的端到端实测：实际后端为本机内核自带的 **Soft-RoCE RXE / RoCE v2**，绑定本轮创建的专用 veth。Nano-VLLM、MiniInfer 和真实 vLLM 的共享缓存路径均通过了发布、查询、读取、发布者退出复用以及读取失败重算验证。新采集的性能矩阵包含 **RDMA 配置组 180 条样本和 TCP 配置组 180 条样本**（各含 60 条真实共享命中请求，另 120 条为完整 Prefill/本地命中对照），全部 360 个请求的生成 Token ID 一致。

这项补测是同一台主机的 RXE loopback 功能和性能覆盖。`ip route get 192.0.2.201` 明确显示 `dev lo`；没有物理 HCA、第二台主机或物理跨机链路，不能视为物理 RDMA 性能。SPDK 仍为 AIO 普通文件 bdev；本轮没有测试 SPDK 原生 NVMe、裸盘或 GPUDirect RDMA。vLLM 的外部 HTTP API 仍使用 TCP；RDMA 选择作用于 Worker 到共享 KV 服务的 Wire V3 RPC。

新目录：`{ROOT}`。本轮重新克隆项目并重新构建，被测提交全程固定为 `e38d0f96fde24875066dc17f8cad26b1a3b9ad5e`，detached HEAD；所有受记录命令运行前校验 HEAD，最终工作树干净，未修改项目源码。[提交状态](raw/commit-final.json)、[克隆日志](logs/clone.log)、[构建配置](environment/CMakeCache.txt)、[配置日志](logs/configure.log)、[构建日志](logs/build.log)。本报告只使用此次补测采集的数据，旧报告的 TCP 数据不参与本轮汇总。

**环境、配置和传输证据**

| 项目 | 本轮观测 |
|---|---|
| 系统 / CPU / 内存 | Ubuntu 22.04.5，Linux 6.8.0-149-generic；i7-13700H，20 逻辑 CPU，约 16 GiB RAM |
| GPU | RTX 4060 Laptop，8188 MiB，驱动 615.71.09 |
| 编译与推理环境 | GCC 11.4、CMake 3.22.1、CUDA Toolkit 13.4.92，Release / CUDA arch 89；系统 Python 中 vLLM 0.31.0 / PyTorch 2.13.0 / torch CUDA 13.0 |
| RDMA 用户态 | Ubuntu rdma-core / librdmacm / ibverbs 39.0-1 |
| RDMA 内核模块 | `/lib/modules/6.8.0-149-generic/kernel/drivers/infiniband/sw/rxe/rdma_rxe.ko`；modinfo: `intree=Y`，内核包签名模块；未构建或加载项目中的 SIW 测试模块 |
| 专用网卡 / 地址 | `kvfrdma0` / `kvfrdma1`，192.0.2.201 / 192.0.2.202；veth MTU 1500，RXE active_mtu=1024 |
| RXE 设备 | `kvfrxe0/1`，ACTIVE / LINK_UP，Ethernet，GID 类型 RoCE v2 |
| 传输范围 | init_net 内同机地址，IPv4 路由经 lo；设备关联专用 veth，没有跨 namespace 或跨主机流量 |
| 文件存储 | ext4 普通缓存文件，位于系统 NVMe 分区；liburing 2.9；SPDK v27.01-pre / DPDK 25.11.0，AIO bdev，`--no-huge --no-pci` |

用户完成一次系统管理员认证后，脚本只加载内核自带模块、创建专用 veth/RXE；未改变已有物理接口、默认路由或认证设置。结束后删除了本轮虚拟网卡和 RXE 设备，标准内核模块保持加载。原始设置、模块 SHA-256、GID、网络路由、前后状态保留在 [environment](environment) 和 [设置脚本/日志](logs/rxe-setup.log)。

传输判定同时使用以下独立证据：

- 服务 READY 明确显示 `transport=rdma`，客户端显式配置 `--kv-transport rdma` 或 `shared_store.network=rdma`，Nano 输出为 `active_transport=RDMA_RSOCKET`。同一端点的 TCP cache STATS 请求失败，RDMA PUT/LOOKUP/GET 成功并核对完整 16384 字节载荷。[端点与数据验证](raw/transport-probe/result.json)。
- 在独立正确性运行中，用输出目录的 LD_PRELOAD 计数器观察真实 librdmacm `rsocket/rconnect/raccept/rsend/rrecv` 调用；实际有 {audit['active_rsocket_payload_processes']} 个进程同时发生有效发送和接收。计数器没有启用于性能测试。[逐 PID 原件](raw/rsocket-audit)、[计数摘要](raw/rsocket-audit-summary.json)、[计数器源码](repro/rsocket_audit.c)。
- 在全部推理负载结束后的单独端点复验窗口，RXE `sent_pkts` 增加 {proof['rxe_delta']['sent_pkts']}、`rdma_sends` 增加 {proof['rxe_delta']['rdma_sends']}、`rdma_recvs` 增加 {proof['rxe_delta']['rdma_recvs']}；原始计数与错误字段均保留。性能期间另有时间序列 [RXE / GPU 采样 CSV](environment/rxe-gpu-telemetry.csv)。
- 原生 `rping -V` 完成 10 次 32768-byte 数据校验往返，客户端与服务端退出码均为 0。[结果](raw/rping-result.json)、[客户端日志](logs/rping-client.log)、[服务端日志](logs/rping-server.log)。

RXE 配置方法参考 [rdma-core 上游 RXE 配置说明](https://github.com/linux-rdma/rdma-core/blob/master/Documentation/rxe.md) 和 [rping 手册](https://github.com/linux-rdma/rdma-core/blob/master/librdmacm/man/rping.1)；这些只用于选择配置方法，不作为本轮测量结果。

**正确性、页数据和重算结果**

| 验证 | 本轮结果 |
|---|---|
| Nano-VLLM 原始 shared_inference，CPU / CUDA | 两个设备路径均通过；显式 RDMA，服务地址 192.0.2.201 |
| Nano 独立进程发布者退出 | 发布 5 个完整页后退出；新消费者的 32-token 输入只实际 Prefill 12 token，跳过 20；本地命中 0 |
| Nano KV 页与输出 ID | 每个设备内的 8 个目标页哈希与冷计算全部相同，前 5 页与发布者全部相同；ID 为 `[160,109,132,41,93,129,112,223]` |
| Nano 未命中 / 服务停止 | 不同输入、租户未命中时零跳过；停止服务后读取失败，重算 32 token，ID 与该设备冷计算一致 |
| Nano 真实坏页，CPU / CUDA | 翻转真实缓存页字节；lookup_hits=1，成功导入页=0、实际跳过=0、prefetch_failures=1，重算 32 token；全部页哈希及输出 ID 恢复到冷计算；服务 CRC 失败增量 1 |
| MiniInfer ↔ Nano，io_uring / SPDK | 4 个方向/后端组合均为独立 CLI 进程；发布者先退出，消费者真实读取 5 页并跳过 20 token；ID 等于冷计算。不同租户及停止服务也正确重算；此项为 CPU |
| 真实双 vLLM Worker | 两个模型服务器同时存活，请求区间重叠；发布者退出后消费者继续运行。两个消费者请求共 external_kv_transfer=1024、local_compute=2、local_cache_hit=0，即每次 513-token 输入实际跳过 512 |
| vLLM 页与 GPU 导入 | 实际客户端页 8192 字节；导出 32 页与服务载荷 SHA-256 匹配，消费者真实检查 32 页 × 2 层=64 个 GPU 层块 |
| vLLM 坏页和服务停止 | checksum mismatch 触发重算；不同租户未命中及服务停止后均与冷计算 ID 相同。成功命中一次加两次重算的总计数：local_compute=1027、external_kv_transfer=512、本地命中=0 |
| 新构建回归 | CTest 49 通过 / 0 失败 / 0 跳过；vLLM audit 25 通过 / 0 失败 / 0 跳过。CTest 中普通共享用例使用 TCP，这 49 项不能全部计作 RDMA 测试 |

Nano 的有效 FP32 页为 1024 字节，线格式按 4096 对齐；5 页实际导入 5120 字节、收到 20480 字节，二者没有混同。CPU 与 CUDA 的冷页哈希仍不逐字节相同，结论限定为各设备内部的共享/冷计算精确一致；未验证混合设备共享。

证据：[Nano 逐请求 CSV](raw/nano-inference.csv)、[逐页哈希](raw/nano-page-hashes.csv)、[CPU 原始进程记录](raw/nano-cpu/transcript.jsonl)、[CUDA 原始进程记录](raw/nano-cuda/transcript.jsonl)、[CPU 坏页](raw/nano-cpu/corruption.json)、[CUDA 坏页](raw/nano-cuda/corruption.json)、[MiniInfer 命令和输出](raw/miniinfer-cross/results.json)、[并发 vLLM](raw/concurrent/test/validation.json)、[vLLM 页哈希](raw/vllm-faults/kv-page-hashes.csv)、[vLLM 故障和指标](raw/vllm-faults/results.json)、[vLLM 计数核对](raw/vllm-faults/integrity.json)、[逐项回归 CSV](raw/test-results.csv)、[完整 CTest 输出](logs/ctest-detail.log)。

两个真实 vLLM 正确性 Worker 使用本轮重新生成的两层 Llama fixture，生成 ID 为 `[9,362,335,336,392,429,498,484]`；不将该 fixture 的启动/请求耗时作为预训练模型性能数据。原 `scripts/test_shared_kv_concurrent.py` 的 main 和断言未修改；外部入口只将其 Bridge 和 Connector 配置补为 `network=rdma`。[入口](repro/rdma_concurrent_entry.py)。

**本轮 TCP 与 Soft-RoCE 性能矩阵**

模型为同一个 Qwen2.5-3B-Instruct BF16，本轮每组重新哈希并加载同一批本地权重，checkpoint_id=`c39d6e3776b260a2667fcabfc8ff0e814e9014e1ba6e2e33cc92538d9196c28b`。输入为相同的 30 个显式 token ID 列表；每个请求 513-token 输入、256-token 公共前缀、8-token 输出，temperature=0、seed=123、ignore_eos；并发固定 1。

所有配置 GPU KV 预算均为 64 MiB，常驻共享服务文件容量均为 512 MiB / 903 个记录槽。full/local 同样保留该容量上限但不读写服务；这不表示不同介质实际占用字节相同。服务 depth=8、io_workers=8、write_workers=4，两个后端统一 threaded 完成模式。vLLM block=16、max_model_len=544、max_num_batched_tokens=2048、max_num_seqs=1、enforce_eager、VLLM_BATCH_INVARIANT=1、OMP_NUM_THREADS=2。

每个服务器预热 3 次；本地命中先在同一个 Worker 预置前缀，共享模式由已退出的独立发布者预置。每种路径两轮各 n=15，顺序 full→local→shared 和 shared→local→full，每组共 n=30。四种配置的固定分组顺序为 RDMA/uring → TCP/SPDK → RDMA/SPDK → TCP/uring；没有进行四组随机交叉，不把小幅差异解释为普遍的后端排名。GPU 时钟、CPU 频率未锁定，显示进程仍运行。

命中来源由 vLLM Prometheus 增量与 Connector 事件、服务 STATS 交叉核对：full 每请求计算 513；local 命中 GPU 256、计算 257；shared 外部导入 256、计算 257、GPU 本地命中 0。每个 Qwen 页 589824 字节，shared 每请求读取 16 页、实际新写 16 页，即各 9 MiB；每组测量各读/新写 270 MiB。统计为 KV 页载荷，未把页头、网络帧或估计的设备字节混入。

TTFT 从发出 HTTP 请求前到收到第一个 SSE token；请求吞吐为连续计时 HTTP 请求窗口内的完成请求数/秒。启动、模型加载、预置、预热和末尾等待后台写回排空均在计时之外，测量窗口内后台写回与请求重叠。全部 360 个请求按相同 prompt 的 12 个配置/路径样本对比，输出 8 个 ID 全部相同。

| 网络 | 后端 | 路径 | n | TTFT P50 ms | P95 ms | 请求/s | 每请求读/新写 MiB |
|---|---|---|---:|---:|---:|---:|---:|
'''
names={'full':'完整 Prefill','local':'GPU 本地命中','shared':'共享命中'}
for r in summary:text+=f"| {'RXE RDMA' if r['network']=='rdma' else 'TCP'} | {r['backend']} | {names[r['mode']]} | {r['n']} | {float(r['ttft_p50_ms']):.2f} | {float(r['ttft_p95_ms']):.2f} | {float(r['req_s']):.3f} | {'9 / 9' if r['mode']=='shared' else '0 / 0'} |\n"
text+='''
这些结果只描述本轮同机软件 RXE 和文件后端；不能推导物理跨机 RDMA/HCA 的性能。原始输入、模型资产哈希、源指标、服务前后快照、排空后的读写计数和全部失败事件均保留。

[360 条逐请求 CSV](raw/performance-requests.csv) · [12 组汇总 CSV](raw/performance-summary.csv) · [完整性核对](raw/integrity.json) · [RDMA/uring](raw/benchmark-rdma-uring) · [TCP/SPDK](raw/benchmark-tcp-spdk) · [RDMA/SPDK](raw/benchmark-rdma-spdk) · [TCP/uring](raw/benchmark-tcp-uring)。

**失败与测试配置问题**

- 初次 rping 指定 size=65536，被当前 rdma-core 39 拒绝，虽错误文本显示上界 65536。改用 32768 后 10 次完整数据校验通过。原日志、初版脚本和失败结果保留：[初次日志](logs/rping.log)、[初始客户端](logs/rping-client-initial.log)、[初版脚本](repro/rping_probe_initial.py)、[失败 JSON](raw/rping-result-initial.json)。属于独立 rping 参数配置问题，未据此判项目 RDMA 失败。
- 附加的 rsocket 元数据汇总最初错误要求至少 6 个有效双向进程，实测为 5；原推理/页校验测试退出 0。改为按实际进程计数保留所有 PID 原件，5 个进程均实际调用 rsend/rrecv。[记录](logs/audit-summary-initial.log)、[最小断言复现](repro/check_initial_audit_assumption.py)。
- vLLM 正常退出日志出现 resource_tracker semaphore 警告；推理与进程退出成功，未单独定位该非致命警告。CTest 含主动故障注入，详细日志中的预期后端错误不计为未处理失败。
- 本轮未复现阻断该单路径 RDMA 软件路径的代码失败。未覆盖物理 HCA、跨机、混合 CPU/CUDA KV 精确一致、GPUDirect RDMA 或 SPDK 原生 NVMe。

**复现和清理**

精确命令、UTC 开始时间、工作目录、PID、退出码、耗时和日志路径在 [commands.jsonl](commands.jsonl)；逐实验分类在 [CSV](raw/experiment-results.csv)。原始 JSON 中的 `/home/wty/...` 是实测路径，保留原样。[清理完成记录](raw/cleanup-complete.txt)、[清理后 RDMA 列表](environment/rdma-after-cleanup.txt)、[清理后网络](environment/network-after-cleanup.txt) 记录了专用设备已删除。

在具备报告所列依赖、支持 RXE 的原生 Linux 上，可在另一不存在的绝对工作目录重跑。创建测试网卡会要求一次本机管理员认证；脚本不接管物理网卡或裸盘：

```bash
bash docs/validation/2026-12-01-rdma-e38d0f9/repro/reproduce.sh \\
  /absolute/new-rdma-validation \\
  /absolute/Qwen2.5-3B-Instruct
```

随机模型由脚本重建，预训练 Qwen 权重需本地提供。所有 GPU 负载顺序执行。运行时缓存镜像和生成权重不上传 Git；省略清单包含大小与 SHA-256。上传包保留全部原始 CSV/JSON/日志、小型 Nano fixture、KV 导出、环境和复现脚本；`.gitattributes` 保留原始换行，`SHA256SUMS` 可核对文件字节。
'''
(ROOT/'REPORT.zh-CN.md').write_text(text)
print('Wrote',ROOT/'REPORT.zh-CN.md')
