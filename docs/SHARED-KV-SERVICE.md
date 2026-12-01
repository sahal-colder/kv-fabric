# 常驻共享 SSD KV 缓存服务

`kvf-cache-service` 是独立于推理 Worker 的常驻进程。vLLM、Nano-VLLM 和 MiniInfer 的 Worker 通过同一套 Wire V3 协议发布、查询和读取 KV 页；SSD、SPDK reactor 和缓存索引由服务持有。Worker 退出不会清空服务的缓存，新的同模型 Worker 可继续复用前缀。服务自身重启时冷启动，丢弃内存索引；本功能没有重新引入快照 save/load 或恢复磁盘索引。

```mermaid
flowchart LR
    A["vLLM Worker A"] <--> S["常驻 KV 服务：索引 / LRU / 配额 / 读写队列"]
    B["vLLM Worker B"] <--> S
    S <--> I["SPDK 或 io_uring"]
    I <--> D[("专用 SSD 区域")]
```

## 实现边界

- 复用 KV-Fabric 的完整模型身份和前缀哈希、V3 帧 CRC 与绝对网络截止时间、生产 StorageBackend、MIFSSD3 页头及数据 CRC。命名空间包含不可变 checkpoint ID、tokenizer/config、KV 布局、租户与页几何，且不依赖 Worker PID、后端种类或服务地址。
- 复用 vLLM 的 CUDA gather/scatter、私有 pinned staging 和 Event。发布先等 GPU→Host 完成，读取先收齐并验证整个响应，再修改目标 staging，全部 GPU 导入完成后才通知 vLLM。查找命中后服务断连/淘汰/坏页仍会回退 Prefill。
- 每个 shard 有有界哈希表和 LRU，删除采用 backward-shift，避免持续淘汰后 tombstone 堆积。页的状态为 EMPTY/WRITING/READY；只有写完并封存的 READY 页可命中。读取 pin 页直到 SSD 校验完成，淘汰不会复用仍被引用的槽。
- 物理句柄的代数与服务 boot 共同限定记录身份：记录的逻辑 version 使用本次 boot 的随机非零 epoch，避免新进程复用槽号时误接受旧进程留下的有效 CRC 记录。新服务仍冷启动，不扫描或恢复旧索引。
- 相同页键和相同长度/CRC 的重复发布复用已有页；冲突数据被拒绝。失败或损坏页不再参与查找。GET 任一页失败，整批响应失败，客户端不导入半批数据。
- I/O 在元数据锁外运行。独立的读/写队列优先处理读取，并限制并发写任务，为读取留出执行槽；读突发达到 8 个且写入可运行时允许一次写入，避免饿死写回。
- 队列总数、网络 lane 数、每客户端在途请求数及字节数均有界。超额返回 `KVF_LIMIT`；后台缓存写入可以放弃，前台请求继续推理。超时的 PUT 可能已完成，重试仍走幂等发布；已经提交的 I/O 排空后才回收缓冲区。
- 普通缓存文件由单个服务持有独占 flock。原生 SPDK 由该服务统一拥有 NVMe，推理 Worker 无需 VFIO、大页或设备切换。

第一版使用 8 个带短锁的元数据 shard 和一个生产 SPDK I/O owner，**没有实现每核无锁索引或多 reactor 扩展**。优先级作用于已接收的 I/O 作业，不提供网络带宽或 accept 队列的优先级保证。服务持有页目录，客户端配置一个固定 endpoint。TCP 和 RDMA rsockets 使用同一组 RPC、连接复用策略和存储队列。服务默认绑定 loopback，适用于受信环境，当前未提供 TLS、认证或自动故障转移。命名空间隔离不代替访问授权。

默认启用客户端连接与缓冲池复用。vLLM 的 C 客户端用 4 个私有 lane，Nano-VLLM 用 2 个，各自独占 socket 和可增长缓冲区；同一 socket 不并发收发。服务复用连接时最多处理 256 次 RPC，空闲 20 ms 后归还网络 lane；客户端在原截止时间内对失效的旧连接重试一次幂等请求。可用 `shared_store.transport` 的 `oneshot`、`connection`、`buffers`、`reuse` 分别消融，默认 `reuse`。固定网络 lane 仍会等待响应，尚未改为网络 epoll 状态机。

`--completion-mode auto` 为默认值：SPDK 采用 `event`，io_uring 采用 `threaded`。本轮完整负载顺序矩阵中，io_uring 的 64 KiB 页曾出现吞吐及 P99 回退；独立纯读复验未复现该回退，因此将负载历史与模式影响分开记录，并保留线程模式作为保守默认；两后端增量对照仍显式固定同一完成模式。

`--completion-mode event` 下，一个调度线程接收完成通知，预先分配请求对象，再继续校验、发布或发起下一页；底层依旧由其 I/O owner 驱动。`--io-workers` 在该模式下表示活动作业上限，不是等待线程数。`--completion-mode threaded` 保留旧的逐作业阻塞线程模式供对照，两者使用相同记录格式、CRC、配额、读优先和 GPU 路径。请求数据和页 pin 在完成消费前一直保留。该修改没有实现每核独立 NVMe channel 或无锁元数据。

服务不需要 GPU。可单独使用 `MINIINFER_WITH_CUDA=OFF`、`NANO_WITH_CUDA=OFF`、`MINIINFER_BUILD_VLLM_BRIDGE=OFF` 构建存储进程；GPU Worker 在另一份构建中启用 bridge/CUDA。

## 使用

```bash
cmake -S . -B build-restart -DCMAKE_BUILD_TYPE=Release \
  -DMINIINFER_WITH_KVFABRIC=ON -DMINIINFER_WITH_URING=ON \
  -DMINIINFER_WITH_SPDK=ON -DMINIINFER_WITH_CUDA=ON \
  -DNANO_WITH_CUDA=ON -DMINIINFER_BUILD_VLLM_BRIDGE=ON \
  -DMINIINFER_VLLM_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89
cmake --build build-restart -j6
ctest --test-dir build-restart --output-on-failure -j6

# io_uring：文件是服务自己的可失效缓存，启动时重置，勿指向其他数据文件。
build-restart/bin/kvf-cache-service --backend uring \
  --target /absolute/dedicated-cache/kv.bin \
  --page-bytes 589824 --capacity 134217728 \
  --depth 16 --io-workers 16 --write-workers 8 --queue 32 \
  --lanes 32 --listen 127.0.0.1:9100

# SPDK：必须使用已核验并授权的专用 bdev/区域，替换设备配置和边界。
build-restart/bin/kvf-cache-service --backend spdk \
  --target /absolute/verified-spdk.json --bdev Samsungn1 \
  --offset 1073741824 --capacity 134217728 --page-bytes 589824 \
  --depth 16 --io-workers 16 --write-workers 8 --queue 32 \
  --lanes 32 --listen 127.0.0.1:9100
```

两条命令是分时对照，不同时接管同一个区域。io_uring 原生裸盘使用额外的 `--raw --offset N`，从不创建或截断设备；设备身份、未挂载状态和备份由原生保护脚本核验。服务本身只按明确的区域参数读写，不会自动绑定驱动或备份整盘。

各 Worker 使用 [配置示例](../config/shared-kv-vllm.example.json)，设置相同不可变 checkpoint 身份和 `shared_store.endpoint`，分别指定日志路径。外部缓存用共享服务 endpoint 配置。vLLM KV 页须为 BF16 NHD、完整 16-token 页，TP=PP=1、单 full-attention group，延续现有 bridge 支持范围。服务最大页大小须为 4 KiB 倍数且不超过 1 MiB，至少配置 8 个记录槽；超出配置的模型会明确报错。

当服务不存在时 Worker 仍可启动，查询失败按缺页 Prefill；服务恢复后后续请求重新查询。服务字段 `backend` 和 `boot` 可经 `Bridge.store.stats()` 查询，Worker 的 `backend` 事件记录启动时发现的后端。

Nano-VLLM 与 MiniInfer 使用 `--remote-kv --kv-cache-endpoint 127.0.0.1:9100`。模型和词表一致的 Worker 可共享完整 FP32 页。FP32 KV 页按 4 KiB 对齐后计入服务页大小。vLLM 与 Nano-VLLM 使用各自的 KV 布局身份。

### RDMA

具备 IB 或 RoCE 设备时，服务使用 RDMA 接口的 IPv4 地址，并设置 `--transport rdma`。vLLM 将 `shared_store.network` 设为 `rdma`。Nano-VLLM 和 MiniInfer 使用 `--kv-transport rdma`。服务和客户端都需要含 rsockets 支持的构建。每条连接只使用所选传输，明确配置 RDMA 时设备缺失会报错。rsockets 在主机缓冲区间传输，CUDA 页仍通过已有的搬运路径导入。

## 协议与观测

新增 opcode 64–67：LOOKUP、PUT、GET、STATS。请求携带 namespace、客户端 UUID、页大小、顺序页哈希和调用超时预算；PUT 额外携带连续页数据。客户端 UUID 用于协作式在途配额，不是认证凭据。单次最多 8 页、总帧最多 8 MiB，LOOKUP 每次最多 64 个完整页。客户端可见状态码沿用 KV-Fabric。

STATS 返回服务 boot、容量、页数、shard 数、队列深度、活动任务高水位、读写/复用/淘汰计数、CRC/IO 失败、配额拒绝、队列等待、后端 I/O/CRC/copy 累计时间、完整进程 CPU 和 uptime。累计并行 I/O 时间不能直接相加当成墙钟时间；`max_active` 是服务任务数，不是实测 NVMe 硬件 QD。

CPU 对照包含整个服务进程及其 SPDK reactor/poller。性能样本区间内的 CPU 从两次服务时钟快照求差；平均核数使用对应的服务 uptime 差。客户端工作墙钟和该 CPU 采样窗口分别记录，包含收集结果期间的服务空转成本。独立内核 IRQ/io-wq 的全部 CPU 不在进程 CPU 中。

## 验证与复现

`shared_cache_uring` / `shared_cache_spdk` 原生测试覆盖独立发布进程退出、四个并发读取进程、完整字节一致、模型 namespace 不匹配、重复发布及冲突、在途字节配额、持续淘汰、真实记录损坏后的 CRC 拒绝与修复、带活动请求退出，以及新服务冷启动。SPDK CTest 使用文件 AIO bdev，原生 NVMe 另测。

```bash
# 已运行的服务：独立进程负载，保留逐请求 CSV，包括所有拒绝/失败。
/usr/bin/python3 scripts/bench_shared_kv.py \
  --endpoint 127.0.0.1:9100 --clients 8 --requests 1000 \
  --page-bytes 589824 --read-percent 90 --out /absolute/new-samples

# 额外的小模型 fixture 可在单张 8-GiB GPU 上同时启动两个真实 vLLM Worker。
/usr/bin/python3 scripts/test_shared_kv_concurrent.py --prepare-model /absolute/new-tiny-fixture
```
