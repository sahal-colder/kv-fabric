# KV-Fabric 性能审查与 CUDA 加载优化（原生 Ubuntu，2026-11-30）

本轮修复 GPU APC 与外部 KV 混合命中时的错误块位置，修复旧逐层保存路径忽略前缀上限的问题，并实现可选的 CPU/文件/TCP 加载双缓冲。**288 MiB CPU→GPU 加载阶段 P50 下降约 32%；完整请求收益较小，不能据此声称整体显著优于 vLLM。** 所有性能数字来自 2026-11-30 同机实测；原始日志、权重、构建、缓存和 profiler 均在仓库外。

## 版本与环境

- GitHub main 基线：`34b21ebe7d405d5b633b5eb9b4b72d3fe9178950`；生产 C/CUDA 基线 `6cfe03365f42ef1e84021c88867c6b4edc63fc1d`，中间仅报告变更。
- 初始加载原型被测本地 commit：`2a2e29071f8f15b87dc073c4bd19c3fe1500d469`（微基准）；混合缓存修复后的被测本地 commit：`001c24e74d2056cd4b524eaf2173b80a9bbf0c2e`（完整模型与故障回退）。远端代码 commit：`da6cef8b340fb6bf2182586d73423df302a1c36b`。远端代码与被测 connector 完整文件 SHA256 均为 `cced1c2d2e6210f6714bb4428a514cc1777d8f13655bf7fdb11a9da6760f08cd`；公开代码 commit 还包含复现脚本/文档，核心 connector 字节相同。
- 原生 Ubuntu 22.04.5 / Linux 6.8.0-149-generic；`systemd-detect-virt=none`；i7-13700H 14核20线程，RAM 15.35 GiB；RTX 4060 Laptop 8188 MiB、CC8.9、driver615.71.09。NVCC13.4.92、GCC11.4.0、CMake3.22.1。
- Python3.12.15、vLLM0.31.0、PyTorch2.13.0+cu130、BF16；性能矩阵使用 `VLLM_BATCH_INVARIANT=1`、`OMP_NUM_THREADS=2`。独立超时重跑使用默认batch-invariant设置并现场重新生成相同设置的参考输出。CUDA eager / FLASH_ATTN；未锁 GPU/CPU 频率、未绑核。逐秒保留 GPU 频率、温度、利用率、显存及主存记录。
- 复用同日 Release C/CUDA build：`-O3 -DNDEBUG`，CUDA arch89，`MINIINFER_WITH_CUDA/URING/SPDK/KVFABRIC`、`MINIINFER_BUILD_VLLM_BRIDGE`、`MINIINFER_VLLM_CUDA`、`NANO_WITH_CUDA` 开启，OpenBLAS开启/OpenMP关闭。优化未修改 C/CUDA；桥库 SHA256 `786daf037d16f6a1c58b0adeab552abfca93d322959a29af3c43b258efdfead0`，目录程序 `5c1051b99f91555b663caa82645d3e1fd2ce607df112589da779bd13f33c4cc7`。
- 本轮文件后端仅使用 UMIS RPEYJ1T24MKN2QWY 系统 NVMe 上的新建私有 ext4 文件，O_DIRECT / liburing2.9，运行时严格检查 `direct-uring-fixed`，没有回退为 POSIX。未写裸设备，未更改 Samsung VFIO/SPDK 服务。
- GPU 作业串行，独立 scope 限制 9 GiB RAM、任务 Swap=0，保留主机可用RAM≥2 GiB、GPU余量≥128 MiB；遇外部计算作业退出。系统原有 Swap 不计为本任务 Swap。日志记录无本任务 OOM/Swap。

模型 Qwen2.5-3B-Instruct：36层、2 KV heads、head size128、block16、每页576KiB。两片 safetensors SHA256：`67347b23fb4165b652eb6611f5e1f2a06dfcddba8e909df1b2b0b1857bee06c2`、`a40d941d0e7e0b966ad8b62bb6d6b7c88cce1299197b599d9d0a4ce59aabfc1d`。输入为固定 seed 的合成 token IDs，不能据此评估回答质量。

## 审查发现与改动

1. **P1 正确性：[混合 GPU/外部命中错位](../../integrations/vllm/kvfabric_vllm/connector.py#L180)。** vLLM0.31.0 在 `update_state_after_alloc` 之后才更新 request.num_computed_tokens。旧 connector 查询使用 scheduler 提供的 GPU 命中位置，分配时却使用仍为0的请求位置计算 end，导致 `[first:end]` 为空、日志报告 hit0 而调度器以为已加载外部 KV。旧 main 和最初优化原型均出现输出 token 不一致。现在贯穿保存 scheduler 查询位置；新增4组非零 GPU命中/请求位置0的回归。独立旧版重现保留不一致的输出 hash，见 [失败样本](data/ubuntu-native-2026-11-30-audit/apc-original-failure.csv)。本问题修复前的 APC 性能不参加排名。
2. **P2 保存开销：[旧逐层分支忽略 save_prefix_tokens](../../integrations/vllm/kvfabric_vllm/connector.py#L506)。** 已为其应用与 CUDA packing 相同的绝对前缀页上限，覆盖开始于上限内、跨越上限、已超过上限及不设上限。没有把旧版多保存8K的请求与不保存 suffix 的请求算成纯搬运加速。
3. **P2 加载串行化：[每个窗口 CPU fetch 后等待 H2D/scatter](../../integrations/vllm/kvfabric_vllm/connector.py#L358)，下一窗口才开始。** 新 `cuda_load_pipeline=true` 使用两组 pinned-host/GPU staging，CUDA event 保护复用，退出时排空全部 GPU 写入；不关闭 CRC/租约验证，不提前报告命中。默认 false；本模型额外占约72MiB pinned host +72MiB device，位于768MiB模型KV预算之外。RDMA保留原有direct receive与chunk选择，共享退出路径也执行GPU排空；本轮未重新测RDMA。
4. **文件并行度可调。** 现有 io_depth 默认4限制 owned-page 读取并行度。本轮评估8/16，没有把16设为全局默认；更高并行度需要更多CPU。文件仍经过记录校验、固定缓冲、CPU staging、H2D/scatter，不能声称为 SSD→GPU 直通。

## 加载阶段微基准

每次加载512页/8192 tokens/288MiB，GPU目的块按固定seed打乱；实际生产 `_load_impl`/C桥/CUDA pack路径。每模式5次预热、30次测量，逐对交替串行/流水线顺序；每次测量后把全部 GPU KV 回读，按 uint8 全字节比对。240/240 个测量加载验证通过，预热亦校验。计时包含最终 GPU 同步，校验与预热在计时外。源数据重复使用，没有强制冲刷 L2，不能称为冷 L2；288MiB超出L2。磁盘 O_DIRECT 绕过 OS page cache，但未清设备缓存。深度4/8/16分组顺序运行，跨深度结果有时间/温度混杂。

GiB/s 为累计有效payload/累计就绪时间，含 fetch/staging/H2D/scatter；CPU cores 是同一加载进程的 process CPU/wall，不含独立目录进程。

| 源 | depth | 流水线 | n | P50 ms | P95 ms | P99 ms | 有效 GiB/s | CPU cores |
|---|---|---|---|---|---|---|---|---|
| cpu | 4 | False | 30 | 68.954 | 71.500 | 79.120 | 4.054 | 1.156 |
| cpu | 4 | True | 30 | 46.765 | 50.925 | 56.597 | 5.914 | 1.228 |
| disk | 4 | False | 30 | 520.572 | 530.346 | 601.438 | 0.537 | 0.504 |
| disk | 4 | True | 30 | 499.232 | 509.515 | 1526.693 | 0.528 | 0.453 |
| disk | 8 | False | 30 | 282.089 | 297.389 | 1491.124 | 0.871 | 0.756 |
| disk | 8 | True | 30 | 259.690 | 269.430 | 270.877 | 1.078 | 0.854 |
| disk | 16 | False | 30 | 193.479 | 198.802 | 203.132 | 1.448 | 1.341 |
| disk | 16 | True | 30 | 171.261 | 174.462 | 174.836 | 1.642 | 1.382 |

CPU depth4 的 P50 68.954→46.765ms，下降32.18%；平均有效吞吐4.054→5.914GiB/s。文件 depth4 的流水线有一次约1.527s长尾，平均有效吞吐反而低于串行，不能只引用其较好P50。depth16流水线 P50 171.261ms、P95 174.462ms，但CPU约1.382 cores；这是设备/并行度与流水线共同效果。CSV保留每对顺序及全部长尾，P99在n30时就是最大值，不能推导生产SLA。

## 完整生成请求

同模型、同30份输入、input16384/shared8192/output16、temperature0/seed123/ignore_eos，HTTP loopback流式 token IDs；2组不同共享前缀交替访问，并发1。GPU KV预算768MiB，KV-Fabric host约1.5GiB（2730页）；native参数 `--kv-offloading-size 1.5`。每个 fresh server 先prime两个8K前缀、4个完整请求预热；2轮×15请求，第二轮模式倒序。GPU缓存自然驱逐，常规计时排除模型启动/prime/warm-up。KV-Fabric保存上限8K，测试期没有额外 suffix 发布；native使用其自身替换/发布策略。

TTFT从HTTP发送前至首token，含排队、KV加载和剩余Prefill；TTOT至完整流读完，TPOT为首至末token间隔/15。分词与JSON组装在计时外。QPS=窗口完成请求数/窗口耗时，窗口包括客户端记录进度/写原始JSON的间隙，不能当作饱和服务QPS；CPU窗口的客户端间隙约67–799ms/15请求，CSV另存请求时间之和与间隙，可能影响约1%量级的小差异；每请求输出16，窗口输出tokens/s=16×QPS。load_total是 connector 后台加载开始到最终GPU排空，包含调度/取数/搬运，不能把它等同TTFT。native没有同口径插桩，记为N/A。分位数nearest-rank；各阶段分位数不能相加。

本轮文件路径 TTFT P50 3700.908→3368.819ms（约下降8.97%），TTOT P50 4546.209→4209.941ms（约下降7.40%），QPS 0.21972→0.23628（约增加7.54%）。该结果同时改变读取深度与流水线，CPU成本见微基准，不能将全部收益归于双缓冲。

CPU三组均启用GPU APC，避免上一报告中 external-only 对 native GPU+CPU 的归因差异。磁盘两组关闭GPU APC，只比较原 depth4 与新流水线/depth16 的外部导入。两组改动联用，不将完整差距归于单个 CUDA kernel。

| 配置 | n | TTFT P50/P95 ms | TTOT P50/P95 ms | TPOT P50/P95 ms | QPS | load P50/P95 ms |
|---|---|---|---|---|---|---|
| fixed_serial_apc | 30 | 3226.224/3242.595 | 4072.601/4090.055 | 56.425/56.603 | 0.24543 | 24.980/28.477 |
| pipeline_apc | 30 | 3208.501/3216.884 | 4049.842/4062.545 | 56.091/56.353 | 0.24504 | 21.314/24.970 |
| native_cpu_offload | 30 | 3199.602/3234.636 | 4045.260/4084.597 | 56.256/56.698 | 0.24136 | N/A/N/A |
| original_disk | 30 | 3700.908/3723.321 | 4546.209/4574.952 | 56.408/56.738 | 0.21972 | 502.590/517.861 |
| pipeline_disk16 | 30 | 3368.819/3385.320 | 4209.941/4229.689 | 56.257/56.522 | 0.23628 | 173.467/179.099 |

| CPU配置 | 实际重算tokens | GPU命中tokens | 外部命中tokens | load失败 | save失败 | save跳过 |
|---|---|---|---|---|---|---|
| fixed_serial_apc | 245760 | 160064 | 85696 | 0 | 0 | 0 |
| pipeline_apc | 245760 | 160064 | 85696 | 0 | 0 | 0 |
| native_cpu_offload | 253952 | 160064 | 77504 | N/A | N/A | N/A |

CPU/native 三组每组总输入491520 tokens。native第二轮有一次额外8192-token重算，保留该请求约5552ms TTFT；其QPS差距包含缓存替换/命中状态，不能归于搬运实现。第一轮 native 的正常命中请求与 KV-Fabric 很接近。两轮动态频率仍会影响几毫秒到几十毫秒的小差异；目前不能证明完整生成稳定优于native。可确认的优势是可选前缀保留策略、已验证的外部KV加载流水线，以及此前报告中的独立缓存服务跨Worker生命周期复用；后者没有在本轮重做，见[原请求级报告](ubuntu-native-2026-11-30-serving-metrics.md)。

## 正确性与失败保留

| 本轮验证入口 | 通过 | 失败 | 跳过 |
|---|---:|---:|---:|
| connector pytest（位置、保存上限、重用、故障、timeout、event drain） | 26 | 0 | 0 |
| 混合APC真实模型初步验证 | 6 | 0 | 0 |
| CPU APC/native正式请求 | 90 | 0 | 0 |
| 文件正式请求 | 60 | 0 | 0 |
| CUDA加载微基准（全字节） | 240 | 0 | 0 |
| CUDA真实模型roundtrip（CPU/disk/cold/hot/partial/timeout） | 8 | 0 | 0 |
| 独立Bridge CPU/disk完整数据及逐出检查 | 2 | 0 | 0 |
| 两个实际Worker的TCP→流水线GPU（CPU/disk×regular/direct×3） | 12 | 0 | 0 |
| 首次超时设置导致种子保存失败（调整故障注入后重跑） | 0 | 1 | 0 |
| 旧版APC缺陷的独立重现（预期失败，保留） | 0 | 1 | 0 |

旧版与初始原型的原始对照各另有一次输出不一致，最初大矩阵因此中断，未补造这些性能单元；本地失败日志和中断原因保留。磁盘协调脚本首次启动曾重复传入Python解释器而退出（尚未启动模型），已保留失败日志并修正重跑。正式150请求全部16个输出ID逐项匹配完整重算参考；GPU/external token来源核对，文件请求实际跳过8192 tokens。150请求无HTTP生成失败；KV-Fabric正式样本没有load/save失败或后台保存跳过，native的KV-Fabric事件指标记N/A；首次超时测试把Worker RPC也设为1ms，冷种子保存先超时，留下1个失败；已改为测试子类在Worker初始化后仅把加载deadline设为1ms，再跑cold与timeout两例，通过回退重算保持相同输出。CPU/disk六例来自首轮，通过的超时两例来自重跑；不将首轮种子失败写成通过。TCP回归每次fresh sink均有4个真实owned miss、4个CUDA chunk，完整18MiB GPU数据校验；这不是物理RDMA性能测试。

同日旧基线 CPU CTest23/23、联合特性CTest55/55见[原主报告](ubuntu-native-2026-11-30.md)。首个远端代码提交 `ef751908ea49dc8bdb2f75b9cd34e150d52edc2a` 的 GitHub CPU CI 两项均通过（Release与Debug+ASan/UBSan，[运行记录](https://github.com/sahal-colder/kv-fabric/actions/runs/46434006946)）。本轮只改Python connector及文档/测试，复用字节未变的C/CUDA构建；没有把基线CTest冒充本次优化版重跑结果。共享服务、Soft-RoCE、裸NVMe/SPDK路径本轮没有重新测量；物理双机RDMA、GPUDirect RDMA、多GPU仍缺硬件条件，未验证。不能用同机多进程替代这些硬件结论。

## 复现与证据

使用独立clone/worktree，保留原Infra/nanovllm工作。设置外部 BUILD、MODEL、RESULTS 和 BASELINE_REPO 后，按 [audit入口说明](../../scripts/audit/README.md) 构建并运行；脚本按固定seed重新生成本次输入。不给 `--reference` 会先重算30份参考输出，本次使用同日已验证参考（权重hash如上）。公开脚本保留与原始runner相同的生成、预热、测量及全字节校验循环；仅移除本机路径、加入CLI。

```bash
cmake -S . -B "$BUILD" -DCMAKE_BUILD_TYPE=Release -DMINIINFER_WITH_KVFABRIC=ON -DMINIINFER_WITH_CUDA=ON -DMINIINFER_WITH_URING=ON -DMINIINFER_WITH_SPDK=ON -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON -DNANO_WITH_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89
cmake --build "$BUILD" -j3
python3 -m pytest -q tests/vllm/test_audit.py
python3 scripts/audit/bench_pipeline_load.py --build "$BUILD" --out "$RESULTS/cpu-load" --tier cpu
python3 scripts/audit/bench_pipeline_load.py --build "$BUILD" --out "$RESULTS/disk-load" --tier disk --depths 4 8 16
python3 scripts/audit/bench_pipeline_serving.py --build "$BUILD" --model "$MODEL" --out "$RESULTS/cpu-apc"
python3 scripts/audit/bench_pipeline_serving.py --build "$BUILD" --model "$MODEL" --out "$RESULTS/disk-serving" --suite disk --baseline-repo "$BASELINE_REPO"
python3 tests/vllm/test_connector_roundtrip.py --model "$MODEL" --library "$BUILD/src/integration/libkvf_vllm.so" --directory "$BUILD/bin/kvfabricd" --out "$RESULTS/roundtrip" --cuda-load-pipeline --require-uring-fixed
python3 tests/vllm/test_pipeline_remote.py "$BUILD" "$RESULTS/remote-pipeline"
```

[逐轮与汇总CSV](data/ubuntu-native-2026-11-30-audit/) 包含加载阶段240条原值、请求150条脱敏原值、10个测量窗口、P50/P95/P99与失败摘要；不上传权重/原始日志/profiler/编译产物。完整原始材料留在本机仓库外 `work/perf-audit/`。未来可再profile磁盘每层小记录和临时读线程成本，评估常驻读线程池/合并I/O；尚无相应收益实测，不作结论。
