> 已新增 [同机 Soft-RoCE RDMA 补测报告](../2026-12-01-rdma-e38d0f9/REPORT.zh-CN.md)：180 个 RDMA + 180 个本轮 TCP 请求、真实页校验和重算均已完成。下文为先前 TCP 验证的历史记录。

# KV-Fabric 独立验证 · 2026-12-01

固定被测提交：`e38d0f96fde24875066dc17f8cad26b1a3b9ad5e`。测试完成后才准备本次上传，本地被测 checkout 保持原提交且无改动。

[完整中文报告](REPORT.zh-CN.md) · [逐项测试 CSV](raw/test-results.csv) · [实验结果与失败分类](raw/experiment-results.csv) · [性能请求 CSV（180 条）](raw/performance-requests.csv) · [性能汇总](raw/performance-summary.csv) · [日志](logs) · [复现脚本](repro)

默认 CTest 17/17、完整 CTest 49/49、vLLM audit 25/25。真实跨进程复用、发布者退出后复用、坏页和未命中重算已验证。TCP、io_uring 文件及 SPDK AIO 文件 bdev 已测；RDMA、Soft-RoCE、跨机 RDMA、SPDK 原生 NVMe、裸盘未测。

Qwen2.5-3B 每组 n=30，513 输入 / 8 输出、并发 1。完整 Prefill / GPU 本地命中 / 共享命中的 TTFT P50：io_uring 为 166.36 / 100.19 / 115.35 ms；SPDK AIO 为 166.91 / 101.01 / 117.95 ms。全部 180 个性能请求的输出 ID 一致。默认构建后端开关和跨 CPU/CUDA 冷页哈希差异见报告中的限制与失败分类。

## 文件完整性

- `REPORT.zh-CN.md` 仅将原报告的本机文件链接改成相对链接，便于 GitHub 浏览；`REPORT.original.zh-CN.md` 为原件。
- 本目录 `.gitattributes` 禁止文本换行转换，以保留 CSV 和日志原始字节。
- `SHA256SUMS` 校验本次上传包；`SOURCE_SHA256SUMS` 保留上传前本地输出校验清单。
- 运行时大缓存镜像没有上传 Git；所有原始 CSV、日志、小型 fixture 的模型与词表、fixture 配置和小型 KV 导出均已保留；两层 Llama 的随机权重可由脚本重新生成。省略文件的原始路径、大小和 SHA-256 见 [OMITTED-ARTIFACTS.json](OMITTED-ARTIFACTS.json)。这些缓存原件仍位于本地原输出目录。
- 命令、日志及 JSON 中的 `/home/wty/...` 是实测时的原始路径，作为证据保留。

## 复现

在仓库根目录、具备报告所列依赖的 Linux 环境中执行，目标工作目录必须尚不存在：

```bash
bash docs/validation/2026-12-01-e38d0f9/repro/reproduce.sh \
  /absolute/new-validation-root \
  /absolute/Qwen2.5-3B-Instruct
```

脚本重新克隆并检出固定提交、重新构建及采集新数据。权重不是本次上传包的一部分；两层 Llama 随机模型权重由脚本重建。不会配置 RDMA 或访问裸盘。
