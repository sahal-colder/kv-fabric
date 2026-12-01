# nano-vLLM C

独立的 C 推理引擎，包含分词、调度、分页 KV、前缀复用、采样和模型加载。
支持 legacy FP32 Llama 权重。从仓库根目录构建：

```bash
cmake -S . -B build-nano -DCMAKE_BUILD_TYPE=Release \
  -DMINIINFER_WITH_KVFABRIC=OFF -DMINIINFER_BUILD_STORAGE=OFF -DMINIINFER_BUILD_INTEGRATION=OFF
cmake --build build-nano -j
./build-nano/bin/nanovllm /path/to/stories15M.bin -z /path/to/tokenizer.bin
```

用 `-DNANO_WITH_CUDA=ON` 构建 CUDA 版，再传 `--device cuda`。这个产品
自带模型映射和默认缓冲区分配。`include/nanovllm/nv.h` 提供直接调用的引擎和
KV 缓存 API。仓库根目录的 `miniinfer` 目标接入 MiniInfer Storage。

## TCP 推理服务（Linux）

`nanovllm` 和 `miniinfer` 可用 `--tcp-listen` 启动 TCP 推理服务，并通过 `--tcp-backend reactor|proactor|ntyco` 选择网络后端。服务加载模型和词表并初始化后端后，输出 `READY <IPv4>:<port>`。

```sh
build-release/bin/nanovllm "$MODEL" -z "$TOKENIZER" \
  --tcp-listen 127.0.0.1:7000 --tcp-backend proactor -n 64
```

| 后端 | 网络执行方式 |
| --- | --- |
| `reactor`（默认） | epoll 就绪事件驱动非阻塞 socket |
| `proactor` | 网络 io_uring 提交并完成 accept、recv、send |
| `ntyco` | NtyCo 为每条连接运行一个协程，收到 socket 或输出事件后恢复 |

构建 Proactor 需要 liburing 开发包，运行时需要内核允许 io_uring。显式选择 Proactor 时，初始化失败会报告错误。三种后端使用相同的推理帧和客户端。

客户端从其他主机访问时，将监听地址设为服务机对客户端可达的 IPv4 地址。接口使用明文 TCP。使用 `--remote-kv` 和 `--kv-cache-endpoint` 可连接共享缓存服务。`miniinfer` 同时支持现有的 SSD 选项。

每个帧为 `uint32` 大端长度、`uint8` 类型、负载。长度包含类型字节。每条连接发送一个 `PROMPT`，并保持连接双向打开，直到收到终止帧。

| 类型 | 方向 | 负载 |
| --- | --- | --- |
| `1` `PROMPT` | 客户端 → 服务端 | 1 到 65536 字节的提示词，使用 UTF-8 字节且不含 NUL |
| `2` `DELTA` | 服务端 → 客户端 | 新生成的文本字节，可跨帧组成完整字符 |
| `3` `DONE` | 服务端 → 客户端 | 空 |
| `4` `ERROR` | 服务端 → 客户端 | 错误文本 |

```python
import codecs
import socket
import struct

prompt = 'The quick brown fox'.encode()
decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
with socket.create_connection(('127.0.0.1', 7000)) as conn, conn.makefile('rb') as stream:
    conn.sendall(struct.pack('!IB', len(prompt) + 1, 1) + prompt)
    while header := stream.read(5):
        length, kind = struct.unpack('!IB', header)
        payload = stream.read(length - 1)
        if kind == 2:
            print(decoder.decode(payload), end='', flush=True)
        elif kind == 3:
            print(decoder.decode(b'', final=True))
            break
        elif kind == 4:
            raise RuntimeError(payload.decode())
    else:
        raise EOFError('inference stream closed without a terminal frame')
```

单个常驻引擎按队列顺序处理请求，保留本地前缀页和 KV-Fabric Worker。服务同时维护最多 32 条连接，断连会移除排队请求或在引擎的下一个安全边界取消执行。接收提示词和待发送数据各有 15 秒的 I/O 时限。发送缓冲区用尽时取消该连接上的生成。启动时的采样参数和 `-n` 适用于每个请求。使用 `--trace` 可以查看每次请求的 Prefill、本地命中和远端命中 Token 数。

## 跨 Worker 前缀复用

`nanovllm` 和 `miniinfer` 通过 `--remote-kv` 访问 [共享缓存服务](SHARED-KV-SERVICE.md)。Worker 对相同模型、词表、KV 布局和租户计算相同页键。读取和写回在后台执行。Worker 退出前排空已排队的写回，缓存随后由常驻服务持有。

| 选项 | 含义 |
| --- | --- |
| `--kv-cache-endpoint IP:PORT` | 服务地址，默认 `127.0.0.1:9100` |
| `--kv-transport tcp\|rdma` | 服务传输类型，默认 TCP |
| `--kv-tenant NAME` | 命名空间租户，默认 `default` |
| `--kv-page-size N` | 每页 Token 数。与 `--block-size` 同时提供时须相等 |
| `--kv-cache-capacity N` | 待完成的写回页数，默认 32，同时受 64 MiB 限制 |
| `--kv-save-prefix-tokens N` | 将写回限制在前 N 个 Token 内的完整页 |
| `--kv-prefetch-timeout MS` | 缓存操作时间上限，默认 1000 毫秒 |
| `--kv-publish-generated` | 允许写回已前向计算的完整生成页。默认只写 Prompt 页 |

本地前缀缺页时，Worker 请求最长连续的外部前缀，并留最后一个 Prompt Token 用于生成 logits。服务未命中或不可用时继续本地 Prefill。Nano-VLLM 的 FP32 页会填充至 4 KiB 对齐，服务端 `--page-bytes` 应至少覆盖填充后的页大小。

嵌入式引擎启用远程 KV 后，`nv_engine_step()` 等待远程页时可以返回零，用 `nv_engine_has_work()` 判断是否还有在途请求。端到端验证运行 `ctest -R nano_shared_inference`，测试检查发布者退出后的完整页、生成 ID 和实际 Prefill 计数。
