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

客户端从其他主机访问时，将监听地址设为服务机对客户端可达的 IPv4 地址。接口使用明文 TCP。使用 `--remote-kv` 和 `--kv-control-endpoint` 可连接 KV-Fabric 目录。`miniinfer` 同时支持现有的 SSD 选项。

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

使用默认 CMake 构建同时启用 KV-Fabric 和 MiniInfer Storage，即可为 `nanovllm` 与 `miniinfer` 传入 `--remote-kv`。`MODEL` 与 `-z PATH` 分别提供检查点和词表，Worker 从实际加载的数据生成身份摘要。

| 选项 | 含义 |
| --- | --- |
| `--remote-kv` | 启用后在本地前缀未覆盖完整页时尝试远程预取。默认关闭 |
| `--stdin` | 每行处理一个提示词并保留缓存，读到 EOF 后退出。与 `-i` 二选一 |
| `--kv-control-endpoint IP:PORT` | 目录地址，默认 `127.0.0.1:9000` |
| `--kv-listen-endpoint IP:PORT` | 本地 Worker 监听地址，默认 `127.0.0.1:0` |
| `--kv-advertise-endpoint IP:PORT` | 其他 Worker 可访问的地址，省略时使用绑定地址 |
| `--kv-tenant NAME` | 命名空间租户，默认 `default` |
| `--kv-page-size N` | 每页 Token 数。与 `--block-size` 同时提供时须相等 |
| `--kv-cache-capacity N` | Worker 的导出页容量，缺省取 `--blocks` |
| `--kv-prefetch-timeout MS` | 预取时间上限，默认 `1000` 毫秒，支持 `1` 到 `30000` |
| `--kv-worker-name NAME` | 固定注册名，适合在重启时替换旧进程注册 |
| `--kv-tp-size N`、`--kv-pp-size N` | 两项均要求为 `1` |

远程 KV 需要本地前缀索引。使用 `-i` 时，CLI 在最后一个请求结束后注销 Worker。使用 `--stdin` 时，CLI 在每条请求后输出本批次前向计数和 Worker 累计远程指标，保留模型、已缓存页和 Worker 注册直到 EOF。在 Linux 交互终端用 `Ctrl+D` 结束输入。

嵌入式服务可让同一个 `NvEngine` 持续接收请求。启用远程 KV 后，用 `nv_engine_has_work()` 判断是否还有在途请求。`nv_engine_step()` 等待远程页时可以返回零。读取完请求结果后，可在引擎空闲时调用 `nv_engine_clear_requests()` 释放结果和回收请求 ID，保留 KV 缓存。

端到端测试见 [远程推理测试](../tests/nanovllm/test_remote_inference.py)。
