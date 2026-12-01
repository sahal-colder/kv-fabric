# KV-Fabric

KV-Fabric 为 vLLM V1、Nano-VLLM 和 MiniInfer 提供跨 Worker 的 KV 前缀缓存。推理 Worker 使用同一个常驻 `kvf-cache-service` 查询、读取和写回完整 KV 页。服务持有索引和 SSD 上的缓存，发布者退出后，兼容的 Worker 仍可复用已写入的前缀。

```text
vLLM V1 / Nano-VLLM / MiniInfer
            │  LOOKUP / GET / PUT（Wire V3）
            │  TCP 或 RDMA rsockets
            ▼
    kvf-cache-service
    前缀索引、读优先队列、LRU、CRC32C
            │  io_uring 或 SPDK bdev
            ▼
           SSD
```

## 构建与运行

需要 Linux 或 WSL、C11 编译器、CMake 3.18+、OpenSSL 和 liburing 2.3+ 开发包。

```sh
cmake -S . -B build-release -DCMAKE_BUILD_TYPE=Release -DMINIINFER_WITH_URING=ON
cmake --build build-release -j
ctest --test-dir build-release --output-on-failure
```

启动服务时，为 `--target` 指定专用的可丢弃缓存文件。服务启动时会重建缓存文件。

```sh
build-release/bin/kvf-cache-service --backend uring \
  --target /absolute/cache/kv.bin --listen 127.0.0.1:9100
```

Nano-VLLM 使用相同模型、词表和租户。分别执行下面两条命令，第一条生成并提交写回后退出。第二条的 `remote_prefill_skipped_tokens` 报告实际复用的 Token 数。

```sh
build-release/bin/nanovllm MODEL -z TOKENIZER -i 'The quick brown fox' -t 0 \
  --remote-kv --kv-cache-endpoint 127.0.0.1:9100 --kv-page-size 4

build-release/bin/nanovllm MODEL -z TOKENIZER -i 'The quick brown fox jumps' -t 0 \
  --remote-kv --kv-cache-endpoint 127.0.0.1:9100 --kv-page-size 4
```

vLLM V1 使用 [Connector 配置示例](config/shared-kv-vllm.example.json)，设置相同的不可变 `checkpoint_id`。Worker 缓存未命中、读取超时或校验失败时由推理引擎执行 Prefill。

| 选项 | 用途 |
| --- | --- |
| `MINIINFER_WITH_RDMA` | `AUTO` 默认探测 rsockets。运行时服务用 `--transport rdma`，客户端选择同一传输。 |
| `MINIINFER_WITH_SPDK` | 构建 SPDK bdev 后端。用 `INFER_SPDK_ROOT` 设置 SDK，服务用 `--backend spdk`。 |
| `NANO_WITH_CUDA` | 启用 Nano-VLLM 的 CUDA 前向、CUDA Graph 和 KV 页复制。 |
| `MINIINFER_BUILD_VLLM_BRIDGE`、`MINIINFER_VLLM_CUDA` | 构建 vLLM C Bridge 和 CUDA 批量 KV 页搬运。 |
| `KVF_BUILD_LEGACY_PEER` | 默认关闭。按需构建旧 Peer C SDK 工具，供历史对照。 |

- [共享服务部署、RDMA 和存储选项](docs/SHARED-KV-SERVICE.md)
- [vLLM V1 Connector](integrations/vllm/README.md)
- [Nano-VLLM 推理网络层和共享缓存选项](docs/nanovllm.md)
- [MiniInfer 存储库与推理 CLI](docs/miniinfer.md)

Nano-VLLM TCP 推理入口支持 Reactor、Proactor 和 [NtyCo](third_party/NtyCo/README.md)。第三方来源与版权见 [推理组件的第三方声明](third_party/nanovllm/README.md)。
