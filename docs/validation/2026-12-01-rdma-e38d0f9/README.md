# KV-Fabric RDMA 补测 · 2026-12-01

[完整中文报告](REPORT.zh-CN.md) · [360 条性能请求 CSV](raw/performance-requests.csv) · [12 组性能汇总](raw/performance-summary.csv) · [逐项回归](raw/test-results.csv) · [实验结果](raw/experiment-results.csv) · [原始日志](logs) · [复现脚本](repro/reproduce.sh)

被测提交固定为 `e38d0f96fde24875066dc17f8cad26b1a3b9ad5e`，重新克隆、重新构建，源码未修改。

本轮 **RDMA rsockets 已实际测试通过**：内核自带 RXE / RoCE v2，绑定专用 veth，实际 IPv4 路由走同机 loopback。真实 rsend/rrecv、RXE 收发计数、RDMA-only 服务端点和逐字节页数据均有记录。不是物理跨机 RDMA 或 GPUDirect RDMA。

Nano-VLLM CPU/CUDA、MiniInfer CPU、真实双 vLLM Worker 均验证了发布者退出复用；真实坏页读取、未命中与服务停止后正确重算。新构建 CTest 49/49、vLLM audit 25/25。

性能使用 Qwen2.5-3B、513 输入 / 8 输出、并发 1、相同 64 MiB GPU KV 和 512 MiB 服务容量。RDMA 配置组 180 条样本 + 本轮 TCP 配置组 180 条样本（各含 60 条真实共享命中请求），每组 n=30，全部输出 ID 一致。RDMA 共享命中 TTFT P50：io_uring 129.58 ms、SPDK AIO 130.83 ms；每请求实际读取/新写各 9 MiB KV。其余路径及 TCP 对照见完整表格。

运行结束后专用 RXE/veth 已删除。所有原始 CSV、JSON/JSONL、日志、环境、小型 Nano fixture、KV 导出及脚本保留；大缓存镜像和可再生成的 Llama 权重见 [省略清单与哈希](OMITTED-ARTIFACTS.json)。预训练 Qwen 权重需本地提供。`SHA256SUMS` 校验上传字节，`.gitattributes` 保留原始换行。

这是对 [先前 TCP 验证](../2026-12-01-e38d0f9/README.md) 的独立补测；先前报告“该轮 RDMA 未测”的历史记录保持原样。
