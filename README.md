# KV-Fabric

Distributed KV cache for LLM inference with cross-worker prefix reuse and tiered GPU, CPU, and NVMe storage.

KV-Fabric 是一套 C11 分布式 KV Cache。目录服务维护 KV 前缀、副本和租约。Worker 默认通过 TCP 直接传输 Tensor，也可使用 RDMA rsockets 数据面，再由 CPU 或 NVIDIA CUDA 导入本地分层缓存。

| 路径 | 职责 |
| --- | --- |
| [src/control](src/control/) | Wire V3、全局目录、心跳、租约与 C SDK |
| [src/worker](src/worker/) | 设备传输、Segment 池、连接池、前缀索引和分层存储 |
| [src/nanovllm](src/nanovllm/) | Nano-VLLM 推理调度、本地和跨 Worker 前缀复用 |
| [integrations/vllm](integrations/vllm/) | vLLM V1 Connector 与共享 KV 缓存接入 |
| [include](include/) | `kvfabric` 与 `miniinfer` 的 C API |
| [tests](tests/) | 控制面、Worker、推理与 Connector 回归 |

常驻 `kvf-cache-service` 可为多个 vLLM Worker 共享 SSD KV 页，支持 SPDK 和 io_uring。服务持续运行时，后续启动的同模型 Worker 可以复用已有前缀。

## 构建与测试

在 Linux 或 WSL 上安装 C11 编译器、CMake 3.18+ 和 OpenSSL 开发包。从仓库根目录一次构建目录服务、CPU Worker 和相关工具。

```sh
cmake -S . -B build-release -DCMAKE_BUILD_TYPE=Release
cmake --build build-release -j
ctest --test-dir build-release --output-on-failure
cmake --install build-release --prefix "$PWD/build-release/install"
```

运行 `build-release/bin/kvfabricd --config config/kvfabric.conf` 启动目录服务。默认监听 `127.0.0.1:9000`。同机和两台 Linux 机器上的 Worker 运行命令见部署文档。

| 可选构建开关 | 用途 |
| --- | --- |
| `-DMINIINFER_WITH_RDMA=AUTO` | 默认探测 rsockets 头文件和库。`ON` 同样探测，`OFF` 构建纯 TCP Worker |
| `-DMINIINFER_WITH_CUDA=ON` | 启用 Worker 的 CUDA C Runtime 搬运，需要 CUDA Toolkit |
| `-DNANO_WITH_CUDA=ON` | 启用 Nano-VLLM 的 CUDA 前向、CUDA Graph 和 KV 页复制 |
| `-DMINIINFER_WITH_URING=ON` | 启用 io_uring 文件后端，需要 liburing 开发包 |
| `-DMINIINFER_WITH_SPDK=ON` | 启用 SPDK bdev 后端，需要 SPDK SDK；需配置专用 bdev |
| `-DKVF_SANITIZE=ON` | 启用 ASan 和 UBSan，Linux 可同时检查泄漏 |
| `-DMINIINFER_WITH_KVFABRIC=OFF` | 构建单机存储或推理组件 |

## Nano-VLLM 远程 KV

`nanovllm` 和 `miniinfer` 默认只用本地前缀缓存。在同时构建 KV-Fabric 与 MiniInfer Storage 时，可用 `--remote-kv` 加入目录。使用 `--stdin` 可在每次生成结束后保持 Worker 在线，继续接收提示词并服务已发布的完整页。

在 Linux 上可用 `--tcp-listen IP:PORT` 启动推理服务，通过 `--tcp-backend reactor|proactor|ntyco` 选择网络后端。三种后端都接收 Prompt 并流式回传生成文本，连接间复用模型和 KV 缓存。[TCP 帧格式与客户端示例](docs/nanovllm.md#tcp-推理服务linux)

在第一个终端启动目录。

```sh
build-release/bin/kvfabricd --listen 127.0.0.1:9000
```

在第二个终端启动 Worker A，输入 `The quick brown fox`，等待 `remote_published_pages` 指标输出，并保持该终端打开。`MODEL` 和 `TOKENIZER` 分别替换为权重和词表路径。

```sh
build-release/bin/nanovllm MODEL -z TOKENIZER --stdin -n 8 -t 0 \
  --remote-kv --kv-control-endpoint 127.0.0.1:9000 --kv-tenant demo --kv-page-size 4
```

在第三个终端运行 Worker B。`remote_prefill_skipped_tokens` 给出实际跳过的 Token 数。

```sh
build-release/bin/nanovllm MODEL -z TOKENIZER -i 'The quick brown fox jumps' -n 8 -t 0 \
  --remote-kv --kv-control-endpoint 127.0.0.1:9000 --kv-tenant demo --kv-page-size 4
```

构建时检测到 Python 3 即会登记推理端到端测试。`ctest --test-dir build-release -R nano_remote_inference --output-on-failure` 会启动独立目录、发布者与消费者，校验生成结果、完整 K/V 页摘要和实际 Prefill 计数。

在具备 IB/RoCE 和可用 IPv4 路由的 Linux 主机上，给发布者和消费者加上 `--kv-transport rdma`，并将 `--kv-listen-endpoint` 指向 RDMA 接口的 IPv4 地址。`miniinfer_worker serve|pull` 在位置参数之后接受同样的传输选项。默认启用 `--kv-rdma-fallback`，无可用设备时会告警并切到 TCP。使用 `--no-kv-rdma-fallback` 验证纯 RDMA，使用 `--trace` 查看 `active_transport`。

## 文档

- [Wire V3 协议](docs/kvfabric-protocol.md)
- [CUDA、io_uring 和双机部署](docs/kvfabric-data-plane.md)
- [常驻 SSD 缓存服务](docs/SHARED-KV-SERVICE.md)
- [vLLM V1 Connector](integrations/vllm/README.md)
- [MiniInfer 存储库与推理 CLI](docs/miniinfer.md)
- [源码阅读指南](docs/READING-GUIDE.md)

TCP 推理服务静态链接 `third_party/NtyCo` 的协程调度器。第三方来源与版权见 [NtyCo](third_party/NtyCo/README.md) 和 [推理组件的第三方声明](third_party/nanovllm/README.md)。
