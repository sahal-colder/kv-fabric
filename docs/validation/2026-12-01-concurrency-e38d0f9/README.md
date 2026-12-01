# KV-Fabric 本轮并发实测

[中文报告](REPORT.zh-CN.md) · [主矩阵 CSV](raw/performance-summary.csv) · [32/64 配对 CSV](raw/pressure-comparison.csv) · [逐项测试状态](raw/test-results.csv)

固定 e38d0f9。512 MiB GPU KV、512 MiB 服务预算，Qwen2.5-3B，513 输入/8 输出。RDMA 为同机 RXE loopback；SPDK 为 AIO 文件 bdev。请求吞吐与完整写回分别报告。
