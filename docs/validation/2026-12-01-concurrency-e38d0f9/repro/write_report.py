#!/usr/bin/env python3
import csv,datetime,json,pathlib
ROOT=pathlib.Path(__file__).resolve().parents[1]
def load(p):return json.loads((ROOT/p).read_text())
def table(headers,rows):
    return '| '+' | '.join(headers)+' |\n| '+' | '.join(['---']*len(headers))+' |\n'+'\n'.join('| '+' | '.join(map(str,r))+' |' for r in rows)+'\n'
def main():
    integrity=load('raw/integrity.json');pressure=load('raw/pressure-integrity.json');comparisons=load('raw/pressure-comparison.json');summary=load('raw/performance-summary.json');follow=load('raw/pressure-performance-summary.json');rec=load('raw/recommendations.json')
    assert load('raw/finalized.json')['complete']
    proof=load('raw/transport-probe/result.json');assert proof['rdma_put_get_lookup_pass'] and proof['verified_payload_bytes']==16384
    telemetry=list(csv.DictReader((ROOT/'environment/rxe-gpu-telemetry.csv').open()))
    delta={k:int(telemetry[-1][k])-int(telemetry[0][k]) for k in ['sent_pkts','rcvd_pkts','rdma_sends','rdma_recvs','send_err','retry_exceeded_err','completer_retry_err']}
    health=dict(first_utc=telemetry[0]['utc'],last_utc=telemetry[-1]['utc'],samples=len(telemetry),rxe_counter_delta=delta,gpu_memory_peak_mib=max(float(x['gpu_memory_used_mib']) for x in telemetry),gpu_temperature_peak_c=max(float(x['gpu_temperature_c']) for x in telemetry))
    (ROOT/'environment/telemetry-summary.json').write_text(json.dumps(health,indent=2)+'\n')
    get=lambda backend,network,mode,c: next(r for r in summary if (r['backend'],r['network'],r['mode'],r['concurrency'])==(backend,network,mode,c))
    r32=get('uring','rdma','shared',32);r16=get('uring','rdma','shared',16);r4=get('uring','rdma','shared',4)
    total=integrity['formal_requests']+pressure['requests']
    text=f'''# KV-Fabric 并发实测：1 / 4 / 8 / 16 / 32，以及 32 / 64 排队压力复核

本轮重新克隆、重新构建并固定测试提交 `e38d0f96fde24875066dc17f8cad26b1a3b9ad5e`，没有修改被测源码。以下数字只来自这一次工作目录的测量，不拼接以前的串行性能数据。原始工作目录：`{ROOT}`。生成时间：{datetime.datetime.now(datetime.timezone.utc).isoformat()}。

**对于“并发应该设多少”，需要区分 HTTP 请求吞吐和完整 KV 写回。** 在这台机器、这一模型和固定预算下，主矩阵的共享命中路径以并发 32 吞吐最高；如果要求每个请求应发布的新 KV 页全部写回，最高已测完整写回档位为 4。并发 8 开始已有写回跳过。此前建议 16 只是待测起点，本轮结果不支持把它称作最优。

RDMA + io_uring：并发 16 为 **{r16['req_s']:.3f} 请求/秒**、TTFT P95 **{r16['ttft_p95_ms']:.1f} ms**；并发 32 为 **{r32['req_s']:.3f} 请求/秒**、P95 **{r32['ttft_p95_ms']:.1f} ms**，但新 KV 实际写回覆盖率仅 **{r32['new_write_coverage']:.2%}**。完整写回的并发 4 为 **{r4['req_s']:.3f} 请求/秒**、P95 **{r4['ttft_p95_ms']:.1f} ms**。不能把高并发跳过写回后的请求吞吐当作完整读写吞吐。

## 本轮环境和真实启用路径

| 项目 | 本轮实际配置 |
| --- | --- |
| 系统 | Ubuntu 22.04.5；Linux 6.8.0-149-generic；x86_64 |
| CPU / 内存 | i7-13700H，20 个逻辑 CPU；约 15 GiB RAM；CPU governor powersave；初始 2 GiB swap 已用满 |
| GPU | RTX 4060 Laptop，8188 MiB，60 W 上限；温度、频率、使用量原始采样见 environment/rxe-gpu-telemetry.csv |
| Python / vLLM | /usr/bin/python3，3.10.12；vLLM 0.31.0，实际导入 ~/.local/lib/python3.10/site-packages；启动器 SHA 见 environment/vllm-runtime.json |
| Torch / CUDA | Torch 2.13.0，Torch CUDA 13.0；驱动 615.71.09；构建 CUDA 架构 89 |
| 模型 | 本地 Qwen2.5-3B-Instruct，BF16；每次配置都重新核对模型文件 SHA-256，见各配置 manifest.json |
| 模型指纹 | c39d6e3776b260a2667fcabfc8ff0e814e9014e1ba6e2e33cc92538d9196c28b |
| 模型运行器 | max_num_seqs=32，max_model_len=544，max_num_batched_tokens=2048，eager，VLLM_BATCH_INVARIANT=1，OMP_NUM_THREADS=2 |
| GPU KV 预算 | 512 MiB；日志报告 14,560 tokens，即 910 个 16-token 页 |
| 共享服务预算 | 512 MiB；实际可用 903 页，含目录/对齐开销；每页 589,824 字节，即 0.5625 MiB |
| 存储服务 | kvf-cache-service，depth=8，io-workers=8，write-workers=4，threaded；各配置单独运行 |
| io_uring | 服务日志 `mode=direct-uring-fixed slots=8`，backend=uring |
| SPDK | SPDK 27.01-pre，git 4828014 / DPDK 25.11.0；ConcurrencyAio 文件 bdev；no-huge、no-pci，reactor-mask=0x1 |
| TCP | KV 服务 transport=tcp，127.0.0.1；vLLM 的用户 HTTP 入口也为 TCP |
| RDMA | KV 服务 transport=rdma，librdmacm rsockets；内核自带 RXE，kvfrxe0 绑定本轮专用 veth kvfrdma0；192.0.2.201 的实际路由为 dev lo |

**RDMA 是同机 Soft-RoCE loopback，不是物理跨机 RDMA；SPDK 是 AIO 普通文件 bdev，不是物理 NVMe 裸盘。** KV 数据经过主机暂存和 rsockets，不是 GPUDirect RDMA。本轮没有适用物理 HCA/跨机或专用裸盘环境，二者均记为未测，不能用本报告推断其性能。没有进行裸盘操作。服务 READY 行逐项核对后端和传输；RXE 包及收发计数记录在遥测 CSV 中。临时 RXE/veth 已在回归后删除，证据见 raw/cleanup-complete.txt 和 environment/*after-cleanup.txt。内核模块保留。

RXE 遥测 {len(telemetry)} 个采样点，发送包计数增量 {delta['sent_pkts']:,}，接收包 {delta['rcvd_pkts']:,}；send_err 增量 {delta['send_err']}、retry_exceeded_err 增量 {delta['retry_exceeded_err']}、**completer_retry_err 增量 {delta['completer_retry_err']}**。因此不能宣称底层 RDMA 异常计数全为零；应用请求/读取/发布失败计数仍为零。该计数变化在高并发压力阶段观察到，未作因果定位，不能等同成物理 RDMA 故障结论。完整计数和 GPU 峰值见 environment/telemetry-summary.json。

## 固定负载和计量方法

- 每个请求输入 513 Token、贪心输出 8 个 Token，ignore_eos，seed=123。输入为明确记录的合成 Token ID，不能外推到任意自然语言或长输出负载。
- 256 个不同输入共享前 256 Token；第 257 个 Token 开始分叉。各配置、各并发和三条路径使用同一组测量输入及顺序；并发 1 只测其中前 64 个，候选并发 4–32 均测全部 256 个。不用先前请求完整命中来冒充前缀命中。
- 完整 Prefill：关闭 APC 和共享连接器，每请求实际计算 513 Token。本地命中：原生 GPU APC 命中 256、计算 257。共享命中：关闭 APC，外部 KV 命中 256、计算 257。每个共享请求读取 16 页，即 **9 MiB**；应写回新增 16 页，即 **9 MiB**，save_prefix_tokens=512。
- 主矩阵为 TCP/RDMA × io_uring/SPDK × 三条路径 × 客户端并发 1/4/8/16/32，共 60 格、13,056 个测量请求。并发 1 每格 64 个；其余每格 256 个。全部分成两轮，模式顺序 full/local/shared 和 shared/local/full；并发先升序再降序。每轮每格样本数分别为 32 或 128。
- 每格重新启动共享服务，清空其目录；本地命中格另重置 GPU APC。每格先种子预热并做 max(4, 2×并发) 个独立输入的预热，待写回和指标稳定后才计时。完整/本地路径也保持相同配置的空闲服务实例，SPDK 的 CPU polling 成本没有被隐去。
- 客户端为 closed-loop ThreadPoolExecutor：一个完成才补下一个；并发数是客户端发出的请求上限。模型运行器始终 32。513+8 Token 的完整序列需约 18.5625 MiB，32 个完整序列约 594 MiB，超过固定 GPU 512 MiB，因此完整/共享路径并发 32 有排队；不能宣称同时驻留 32 个完整序列。
- 512 MiB 指 GPU KV 池，另有模型、CUDA 工作区及连接器暂存的显存/主机内存开销；不是三条路径总显存恰好相等。实际总显存遥测单独保留。
- TTFT 从线程实际发送 HTTP 到收到第一批输出 Token ID，排除了客户端线程池尚未发出的队列时间；包含服务器排队。吞吐为该格全部请求数 / 从提交首批到最后一个 HTTP 完成的窗口，包含填充和排空，**不含启动、种子、预热和最后后台发布 drain**。这是请求吞吐，非存储服务持续带宽。
- 汇总 QPS 使用两轮样本数 / 两轮窗口总时间；P50/P95/P99 为两轮所有请求合并后 nearest-rank 分位数。每 250 ms 采样的 running/waiting/KV usage 只报告采样最大值。两轮不是大量独立重复，未估计置信区间，也不称为全局最优。
- HTTP 完成后另等待发布和 Prometheus 完成数/Token 来源指标追平，核对前后服务 read_pages/written_pages 差量。统计的是 KV **载荷字节**，不包括协议头、元数据、重传、PCIe 或文件系统放大；stored 事件和服务实际写页数逐一对账。部分发布和完全跳过都会降低写回覆盖率。

## 主矩阵：共享命中

下表每格并发 1 的 N=64，其余 N=256。读取均为 9 MiB/请求；写回为实际总载荷 / 请求数。完整数据还包含 P50/P99、E2E、来源、抢占和采样队列。

'''
    text+=table(['后端','KV 传输','并发','请求/秒','TTFT P95 ms','写回 MiB/请求','新写回覆盖率','跳过影响请求'],[[r['backend'],r['network'],r['concurrency'],f"{r['req_s']:.3f}",f"{r['ttft_p95_ms']:.1f}",f"{r['written_mib_per_request']:.3f}",f"{r['new_write_coverage']:.2%}",r['requests_with_save_skipped']] for r in summary if r['mode']=='shared'])
    text+='\n![吞吐与 TTFT](plots/throughput-latency.png)\n\n![实际写回覆盖率](plots/writeback-coverage.png)\n\n## 三条路径的对照\n\n下表用相同并发比较 full / local / shared 的请求吞吐和 TTFT P95，单位分别为请求/秒与 ms。完整 60 格原始数字见 raw/performance-summary.csv。\n\n'
    text+=table(['后端','传输','并发','full QPS / P95','local QPS / P95','shared QPS / P95'],[[b,n,c]+[f"{get(b,n,m,c)['req_s']:.3f} / {get(b,n,m,c)['ttft_p95_ms']:.1f}" for m in ['full','local','shared']] for b in ['uring','spdk'] for n in ['tcp','rdma'] for c in [1,4,8,16,32]])
    text+='\n## 并发 32 / 64 的独立配对复核\n\n触发规则预先写入脚本：如果共享路径 32 的 QPS 比 16 高超过 5%，再对该配置复核客户端 32/64；每档 N=512、两轮各 256，顺序 32→64 后反向。模型端 max_num_seqs 仍为 32，GPU/服务预算仍为 512 MiB，三路径主矩阵不变。第二轮重置缓存后复用同一批 256 个输入，结果逐条对照主矩阵完整 Prefill 的 Token ID。此表是更长测量窗口的配对数据，不能与主矩阵 32 档的 N=256 直接合并求“提升”。\n\n'
    text+=table(['配置','32 请求/秒','64 请求/秒','64 相对变化','32 P95 ms','64 P95 ms','≥95%峰值最小档'],[[r['config'],f"{r['client32_req_s']:.3f}",f"{r['client64_req_s']:.3f}",f"{r['gain_fraction']:+.2%}",f"{r['client32_ttft_p95_ms']:.1f}",f"{r['client64_ttft_p95_ms']:.1f}",r['knee_95pct_concurrency']] for r in comparisons])
    text+='\n'+table(['后端','传输','客户端并发','实际写回覆盖率','跳过影响请求','模型运行器上限'],[[r['backend'],r['network'],r['concurrency'],f"{r['new_write_coverage']:.2%}",r['requests_with_save_skipped'],32] for r in follow])
    text+='\n64 档是排队压力测试，不是 64 个 GPU 驻留序列，也不是硬件 RDMA 带宽测量。若收益很小而 P95 增长明显，可选 32 控制排队；若只看该有限窗口的最高请求吞吐，应按此配对表选择其较高点，同时承认写回覆盖率和延迟代价。\n\n## 如何设置并发\n\n'
    text+=table(['后端','传输','主矩阵请求吞吐最高档','其写回覆盖率','主矩阵≥95%峰值最小档','完整写回最高已测档'],[[r['backend'],r['network'],r['peak_tested_concurrency'],f"{r['peak_new_write_coverage']:.2%}",r['knee_95pct_concurrency'],r['complete_write_concurrency']] for r in rec])
    text+='\n配对复核的四种配置中，64 的请求吞吐比 32 高约 0.54%–1.48%，但 TTFT P95 从约 2.0–2.2 秒增加到约 4.8–4.9 秒；四项的 ≥95% 峰值最小档均为 **32**。因此本轮实际建议为 **32 并发**；只取测试中数值最高的请求吞吐点则为 64，其微小优势未给出统计显著性保证。完整写回要求另按下述 4 并发处理。\n'
    text+='''
如果目标是持续复用新请求的 KV，建议以 **4** 作为当前未改代码版本、这套固定配置的完整写回起点。4 与 8 之间没有逐一测 5/6/7，因此不声称 4 是精确极限。如果业务允许最佳努力缓存发布，可按主矩阵/配对复核的最高 QPS 档设置；32 比 16 更接近请求吞吐峰值，但必须接受更高 TTFT 和不完整发布。没有在本轮修改连接器、增加写回槽位、调整缓存容量或换硬件来混入“优化后”数据。

观察到的代码行为：`integrations/vllm/kvfabric_vllm/connector.py` 为 CUDA 发布配置 4 个 `_write_slots`，全部忙时记录 `save_skipped reason=staging busy` 并跳过剩余窗口。高并发有整请求未发布，也有只发布部分页的请求；这不是 HTTP 错误或读取重算，生成输出仍然正确。未来请求是否命中不能由当前请求正确性替代证明。

## 正确性、回归和失败记录

'''
    text+=f'''- 正式主矩阵 {integrity['formal_requests']:,} 个请求，加配对复核 {pressure['requests']:,} 个，共 **{total:,}** 个，所有生成 Token ID 与相同输入的完整 Prefill 一致；256 个不同输入。烟测 192 个独立记录，不参与选点。
- 所有正式测量的 Token 来源、每请求外部读取 16 页/256 Token、服务实际写页与发布事件对账通过。HTTP/读取/发布失败计数均为 0，GPU 抢占为 0；**写回跳过事件不是零**，逐格记录在 CSV，不能归入全部读写成功。
- 本轮另开 RDMA-only 服务端点，独立 PUT / LOOKUP / GET **4 页、16 KiB**，逐字节校验通过，RXE 计数增加；对同一端点使用普通 TCP RPC 失败，排除把 TCP 当成 RDMA。原始页哈希、前后计数和错误见 raw/transport-probe/result.json（发布包内位于该目录的 evidence.tar.gz）。此探针在计时完成后运行。
- 本轮重新构建后 CTest **49 通过 / 0 失败 / 0 跳过**，tests/vllm/test_audit.py **25 通过 / 0 失败 / 0 跳过**。每项名称、状态和耗时见 raw/test-results.csv；JUnit 和完整日志保留。
- 开始编排时 `--timeout` 放在 argparse.REMAINDER 的位置参数后，子进程尝试执行 `--timeout` 而报 FileNotFoundError；未启动模型或产生测量请求。属于测试编排配置问题，修正参数顺序后重新开始；最小复现：`python3 repro/run_logged.py sample --timeout 1 -- /bin/true`，正确为 `python3 repro/run_logged.py --timeout 1 sample -- /bin/true`。错误日志见 logs/*-launch-initial.log 与 logs/launch-parameter-error.log。
- RXE 非零异常计数的来源尚未定位，不能仅凭这一计数归类为应用代码错误或硬件错误。已保留的最小测试范围是单配置 `bench_pressure.py --backend uring --network rdma ... --samples 512`（SPDK 配置也观察到增量）；尚未缩小到单个 RPC 或证明必现。raw/rxe-counter-observations.json 给出每次计数变化的 2 秒时间窗及附近结果文件时间，可能含预热/收尾，不作请求级因果判断。
- 本轮是并发性能补测；发布者退出复用、坏页/服务停止重算等故障情形没有在这组性能数据中重新注入。以前报告保留为独立历史轮次，不拿其结果充作本轮样本。

## 复现与原始文件

前提：同等 CUDA/vLLM/模型环境，liburing、librdmacm/RXE，SPDK 安装于 /opt/spdk；专用 veth 名称/文档地址不能被其他任务占用。脚本仅新建、删除自己的虚拟网卡，不操作物理接口或裸盘。管理员认证仅用于内核模块和专用虚拟设备。

```bash
bash repro/reproduce.sh /absolute/new-linux-output /absolute/Qwen2.5-3B-Instruct
```

单项实际运行形式（在 source 目录；完整 argv、起止 UTC、退出码见 commands.jsonl）：

```bash
python3 ../repro/run_logged.py --timeout 3600 sweep-rdma-uring -- \\
  /usr/bin/python3 ../repro/bench_concurrency.py --model /absolute/Qwen2.5-3B-Instruct \\
  --backend uring --network rdma --tag sweep-rdma-uring
python3 ../repro/run_logged.py --timeout 1800 pressure-rdma-uring -- \\
  /usr/bin/python3 ../repro/bench_pressure.py --model /absolute/Qwen2.5-3B-Instruct \\
  --backend uring --network rdma --tag pressure-rdma-uring --samples 512
ctest --test-dir ../build --output-on-failure --output-junit ../raw/ctest.xml -j1
/usr/bin/python3 -m pytest -v -ra tests/vllm/test_audit.py --junitxml=../raw/pytest-audit.xml
```

| 路径 | 内容 |
| --- | --- |
| raw/performance-summary.csv、raw/recommendations.csv | 主矩阵 60 格与选点规则 |
| raw/pressure-performance-summary.csv、raw/pressure-comparison.csv | 独立配对复核；不混入主矩阵 |
| raw/sweep-*/requests.csv、raw/pressure-*/requests.csv | 每请求时间、输入哈希、输出 Token ID、命中来源、跳过和发布 Token 数 |
| raw/*/round*-*/c*/requests.jsonl | HTTP 采集原始逐请求记录；CSV 另附关联的连接器事件和一致性检查 |
| raw/*/round*-*/c*/result.json | 每轮、每格原始窗口、服务前后计数、读写量、错误与排队 |
| raw/*/round*-*/c*/metrics-*.txt、scheduler-samples.jsonl | Prometheus 原始前后快照与运行/等待/KV 采样 |
| raw/*/round*-*/events.jsonl、vllm.log | 连接器事件及模型启动/调度日志 |
| raw/*/round*-*/c*/service.log、bootstrap/service.log | READY 和存储实现、SPDK AIO/no-pci、io_uring 模式证据 |
| raw/*/inputs.json、manifest.json | 完整输入和模型/预算/样本/调度配置 |
| environment/ | 系统、版本、RXE 实际设备/路由、GPU 与 RXE 计数遥测 |
| raw/test-results.csv、raw/ctest.xml、raw/pytest-audit.xml | 每项通过/失败/跳过记录 |
| logs/、commands.jsonl、repro/ | 构建/回归/编排日志、原始命令和复现脚本 |
| raw/commit-final.json | 被测提交固定、工作树干净的终检 |

本地原始文件均保持未压缩。GitHub 包直接保留各配置的 requests.csv、summary.json、manifest.json，以及汇总 CSV、环境、复现脚本和图。每个 raw/sweep-*、raw/pressure-*、raw/smoke-* 下的完整逐格目录、输入、事件及日志以同目录 evidence.tar.gz 无损打包；顶层 logs 同样打包。聚合请求 CSV 和 CTest 完整日志另作 .gz。上表目录路径指还原后的原始结构。

```bash
tar -xzf raw/sweep-rdma-uring/evidence.tar.gz -C raw/sweep-rdma-uring
tar -xzf logs/evidence.tar.gz -C logs
gzip -dk raw/all-requests.csv.gz
sha256sum -c SHA256SUMS
```

原始名称/字节数/SHA-256 与压缩成员映射见 PACKAGING.json。模型权重、构建产物和运行时缓存暂存文件不上传；缓存页读写统计、Token ID、输入、时间和日志均保留。包内 SHA256SUMS 校验发布字节；原始数据的本地绝对路径保留在记录中。上传只新增报告和证据，不改变被测源代码。
'''
    (ROOT/'REPORT.zh-CN.md').write_text(text)
    (ROOT/'README.md').write_text('# KV-Fabric 本轮并发实测\n\n[中文报告](REPORT.zh-CN.md) · [主矩阵 CSV](raw/performance-summary.csv) · [32/64 配对 CSV](raw/pressure-comparison.csv) · [逐项测试状态](raw/test-results.csv)\n\n固定 e38d0f9。512 MiB GPU KV、512 MiB 服务预算，Qwen2.5-3B，513 输入/8 输出。RDMA 为同机 RXE loopback；SPDK 为 AIO 文件 bdev。请求吞吐与完整写回分别报告。\n')
    print('report written',total)
if __name__=='__main__':main()
