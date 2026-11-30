# 原生 Ubuntu 请求级指标与项目优势：KV-Fabric（2026-11-30）

实际测试日期 2026-11-30（Australia/Perth）。生产代码被测 SHA：`6cfe03365f42ef1e84021c88867c6b4edc63fc1d`；本轮 checkout `372a65bddf932800bc76f967ce82ab56597312da`，两者之间仅报告/CSV变化。生产库、默认vLLM connector未修改；**仅一项明确标注的旧路径诊断使用仓库外 connector 副本修正保存上限**，见后文。主报告包含 CPU/联合Release构建、CTest、跨Worker生成、Soft-RoCE和共享服务基线：[完整测试报告](ubuntu-native-2026-11-30.md)；[专用裸盘/Soft-RoCE/单GPU IPC补测](ubuntu-native-2026-11-30-hardware-followup.md)。本页新增真实3B模型的请求/容量/重启指标，不使用历史简历数字补缺。

## 有实测依据的项目优势

- **长上下文前缀复用降低等待时间并提高完成吞吐**：Qwen2.5-3B-Instruct BF16、输入16384/共享8192/输出16、并发1，完整Prefill→CPU批量KV复用，TTFT P50 5.606→3.266 s（降低41.75%），TTOT P50 6.451→4.105 s；窗口QPS 0.1549→0.2435（增加57.26%）。每请求实际跳过8192个Prefill tokens，输出16个token ID均与重算基线一致。TPOT基本不变，收益主要来自Prefill。
- **批量搬运压缩提交次数，阶段计时与完整请求分别验收**：同一288MiB导入，Nsight Systems实际统计旧逐页18432次16KiB H2D→批量4次72MiB H2D；匹配保存量的旧路径诊断→生产批量路径，H2D/scatter/sync阶段P50 221.235→29.754ms。该诊断是分组运行的阶段对照；不能把旧生产路径额外发布数据造成的整请求差异全部归因于H2D。
- **分层缓存、存储与生命周期能力有独立证据**：下文加入GPU容量压力和vLLM原生CPU offload、两个独立consumer重启、固定缓冲I/O、页缓存驻留和SPDK→GPU就绪验证。硬件/软件路径与失败、跳过记录分开，适用范围按实际负载限定。

## 主机、软件与构建

原生 Ubuntu 22.04.5 LTS，Linux 6.8.0-149-generic，systemd-detect-virt=none；i7-13700H（14 核/20 线程），RAM 15.35 GiB；单张 RTX 4060 Laptop 8188 MiB，CC 8.9，Driver 615.71.09，NVCC 13.4.92；GCC 11.4.0、CMake 3.22.1。Release -O3/-DNDEBUG，CUDA arch=89，无 fast-math，构建并行度3，性能进程没有锁频。CPU 线程与每项计时边界见下文。笔记本动态频率、图形桌面和共享主机构成适用边界。

构建、权重、原始逐请求日志、workload token IDs、资源遥测、完整 profiler、裸盘快照及外部 helper 均留在仓库外。只上传本报告和脱敏摘要/逐轮 CSV；原有 Infra、nanovllm 工作保留。测试是本次实际执行，不沿用简历中的历史数字。

Qwen服务：Python3.12.15，vLLM0.31.0，PyTorch2.13.0+cu130；CUDA eager、FLASH_ATTN，`VLLM_BATCH_INVARIANT=1`，OMP线程2。Qwen2.5-3B-Instruct BF16，36层、KV heads2、head_dim128；KV每token36864B，页长16，每页576KiB，8192个token为288MiB。两个safetensors分片SHA256：`67347b23fb4165b652eb6611f5e1f2a06dfcddba8e909df1b2b0b1857bee06c2`、`a40d941d0e7e0b966ad8b62bb6d6b7c88cce1299197b599d9d0a4ce59aabfc1d`。

沿用CPU Release（23通过/0失败/0跳过）和CUDA/io_uring/SPDK/vLLM bridge联合Release（55通过/0失败/0跳过）。跨Worker前缀、Reactor、Proactor、NtyCo、CUDA、SPDK生命周期等状态见主报告。本轮额外构建同一SHA的 CUDA＋vLLM bridge、URING=OFF/SPDK=OFF 版本用于真正的 POSIX 对照，日志断言 `direct-posix`；联合版本断言 `direct-uring-fixed`，liburing2.9≥2.3，没有静默回退。

主矩阵GPU KV上限805306368B（768MiB），max_model_len16416，max_num_seqs4，max_num_batched_tokens2048，enforce_eager。KV-Fabric host cache2730页、约1.50GiB，load_timeout30s/lookup3s，cuda_batch开关显式配置。私有普通文件在系统UMIS NVMe的ext4上，O_DIRECT；磁盘层每layer记录16KiB payload＋4KiB头，owned读取窗口、默认I/O深度4，不是裸盘/SPDK后端。无全局drop_caches，无L2驱逐。

Qwen任务用systemd独立scope限制MemoryMax=9GiB、MemorySwapMax=0，主机可用内存保留2GiB、显存余量128MiB；主机原有Swap保留。每秒保存自己的GPU/主存遥测，串行运行各GPU实验；资源限制、OOM/Swap信息见本机原始日志。小模型和CUDA helper使用主报告guard。

主矩阵、容量、重启、诊断、深度消融和两次profiler的采样均未发现本任务cgroup Swap或OOM事件。主矩阵及额外四组实验合计720个稳态Qwen请求输出ID验收通过；另有重启首请求2条、Nsight下6条独立ID验收，不混进无profiler性能分布。后续17阶段全部exit0；分项样本数见各节。

## 指标、基线与正确性

TTFT=请求开始至首个 token；TTLT=至最后一个 token；TTOT=至请求完整结束；TPOT=(TTLT−TTFT)/(输出 token 数−1)。ITL 是观察到的相邻 token/chunk 间隔。QPS=成功完成请求数/完整测量窗口 wall 时间，输出 tokens/s=成功输出 token 总数/同一窗口时间，均不是 1/P50。多轮 QPS 按总完成数/总时间合并。

分位数采用 nearest-rank，不平均各轮 P95。表格 `P50/P95` 单位均为 ms；CSV 另含 P99、TTLT、ITL 和逐轮原值。每配置30个请求时 P99 就是最大值，不能作为稳定生产 SLA。所有百分比只比较同模型、同输入和采样设置的对应项。

Qwen输入是固定seed生成的预分词token IDs，用于可重复性能/等价性验证，不是回答质量评测。temperature0、seed123、ignore_eos、输出固定16/32个tokens、HTTP loopback流式返回token IDs。TTFT从HTTP发送前开始（JSON构造和分词在计时外），包括排队、KV加载/剩余Prefill、采样和首token传输；TTOT至流完整读完。模型/Worker启动不含在常规请求表内，重启表单列。

每case先发布共享前缀，做3个同长度完整请求的**串行**预热并重置GPU前缀缓存；2轮×15个不同suffix请求。同一case跨模式使用完全相同30份输入；第二轮倒序运行模式和case。并发采用closed-loop线程池1/2/4，QPS窗口含请求创建/HTTP和线程池收尾；后台发布排空在窗口外另有逐轮耗时。16K并发2受768MiB KV约束，实际只容纳1个完整长请求，排队计入TTFT/TTOT，不能声称同时跑两个完整长上下文。主矩阵没有抢占。

510/510请求完成、输出ID与对应完整Prefill参考完全一致；每请求的external-token事件及vLLM token-source指标核对实际跳过2048/8192 tokens；load failure0/save failure0/生成失败0/多token chunk0。4K高并发存在47次 `save_skipped: staging busy`（CPU batch16，uring31），是有界staging下的后台保存跳过，不能说每请求均发布成功。4K配置保存上限仍为8192，因此允许发布新suffix；16K优化路径只保留8K公共前缀，测量请求没有新增保存。逐轮CSV保留跳过量和实际保存量。

### 相同16K输入/8K共享/16输出，并发1（每模式n=30）

| 模式 | TTFT P50/P95 | TTFT P99 | TTOT P50/P95 | TPOT P50/P95 | QPS | 输出tokens/s |
|---|---|---|---|---|---|---|
| recompute | 5606.167/5633.116 | 5635.899 | 6450.702/6482.887 | 56.294/56.662 | 0.1549 | 2.478 |
| cpu_legacy | 22808.106/23748.450 | 23912.796 | 23657.925/24605.101 | 56.797/57.723 | 0.0452 | 0.724 |
| cpu_batch | 3265.681/3276.024 | 3279.402 | 4104.701/4114.965 | 55.926/56.120 | 0.2435 | 3.896 |
| disk_posix | 3614.226/3623.666 | 3627.866 | 4454.739/4466.720 | 56.008/56.296 | 0.2245 | 3.593 |
| disk_uring | 3711.560/3723.468 | 3726.053 | 4554.785/4568.035 | 56.076/56.339 | 0.2196 | 3.513 |

表中输出tokens/s包含完整Prefill和请求收尾。另按每请求首token→末token的15个输出间隔计算，完整Prefill/CPU复用的Decode-only生成速度P50分别为 17.761/17.875 tokens/s；该数字排除TTFT，不能与上表总窗口吞吐混用。

### 全部workload矩阵（每行n=30，详细P99/ITL见CSV）

| 输入/共享/输出 | 并发 | 模式 | TTFT P50/P95 | TTOT P50/P95 | QPS | 保存跳过 |
|---|---|---|---|---|---|---|
| 4096/2048/32 | 1 | recompute | 1102.033/1108.187 | 2481.214/2494.422 | 0.4031 | 0 |
| 4096/2048/32 | 2 | recompute | 1242.119/2266.076 | 3648.560/4148.567 | 0.5342 | 0 |
| 4096/2048/32 | 4 | recompute | 2283.380/4505.670 | 5762.905/7975.228 | 0.6791 | 0 |
| 16384/8192/16 | 1 | recompute | 5606.167/5633.116 | 6450.702/6482.887 | 0.1549 | 0 |
| 16384/8192/16 | 2 | recompute | 12089.436/12108.823 | 12938.853/12958.760 | 0.1547 | 0 |
| 16384/8192/16 | 1 | cpu_legacy | 22808.106/23748.450 | 23657.925/24605.101 | 0.0452 | 0 |
| 4096/2048/32 | 1 | cpu_batch | 592.171/599.174 | 1961.569/1984.828 | 0.5078 | 0 |
| 4096/2048/32 | 2 | cpu_batch | 891.485/1412.913 | 2803.150/3327.608 | 0.6985 | 0 |
| 4096/2048/32 | 4 | cpu_batch | 1972.567/2551.114 | 3892.194/4501.668 | 0.9926 | 16 |
| 16384/8192/16 | 1 | cpu_batch | 3265.681/3276.024 | 4104.701/4114.965 | 0.2435 | 0 |
| 16384/8192/16 | 2 | cpu_batch | 7355.995/7370.568 | 8192.207/8208.321 | 0.2440 | 0 |
| 16384/8192/16 | 1 | disk_posix | 3614.226/3623.666 | 4454.739/4466.720 | 0.2245 | 0 |
| 4096/2048/32 | 1 | disk_uring | 705.145/813.883 | 2085.478/2203.577 | 0.4705 | 0 |
| 4096/2048/32 | 2 | disk_uring | 894.214/1464.218 | 2812.746/2852.596 | 0.6884 | 10 |
| 4096/2048/32 | 4 | disk_uring | 1972.576/2664.315 | 3933.470/4621.779 | 0.9699 | 21 |
| 16384/8192/16 | 1 | disk_uring | 3711.560/3723.468 | 4554.785/4568.035 | 0.2196 | 0 |
| 16384/8192/16 | 2 | disk_uring | 8222.891/8248.691 | 9063.866/9084.930 | 0.2206 | 0 |

### 公平归因：旧逐页路径与批量路径

生产旧路径 `cuda_batch=false` 没有应用 `save_prefix_tokens=8192`：公共8K已命中时仍保存额外的8K suffix，每请求额外288MiB（本轮30请求累计保存245760 tokens）；批量路径新增保存0。旧路径TTFT P50 22808.106ms 因此不是相同发布量的CUDA消融，**不把这个整请求差距当作纯搬运优化倍率**。

为匹配工作量，复制connector到仓库外，仅给旧分支加入同样的绝对前缀页数上限；其余生产库/逐页导入保持原样。诊断SHA256 `7354e8195abbdb0e2476fab42ca5e8d5b8fa6e5ad94568176605f11285272e99`；30请求均导入8192、额外保存0、输出ID匹配。该诊断分组运行，未与批量路径逐轮交替，不能作为严格因果置信区间；原生产旧路径结果仍保留。

| 路径/条件 | TTFT P50/P95 | TTOT P50/P95 | QPS | KV load总计 P50/P95 | fetch P50/P95 | H2D+scatter+sync P50/P95 |
|---|---|---|---|---|---|---|
| 生产旧路径（额外发布8K） | 22808.106/23748.450 | 23657.925/24605.101 | 0.0452 | 443.570/473.545 | 199.197/225.367 | 238.495/259.461 |
| 旧路径匹配上限诊断 | 3639.281/3667.531 | 4492.825/4526.440 | 0.2210 | 409.763/430.118 | 180.073/195.676 | 221.235/234.779 |
| 生产批量路径 | 3265.681/3276.024 | 4104.701/4114.965 | 0.2435 | 75.837/79.490 | 45.000/49.147 | 29.754/31.226 |

阶段分位数不能相加当作总时间。load总计包括Python/C桥取数和同步；batch同时使用owned快照与向量CUDA，不把所有load收益归于单个kernel。H2D提交/同步范围来自未挂profiler的事件计时；Nsight只用于单独核验调用次数，profiler下时延不混入请求表。

| Nsight模式 | 请求数 | 每请求payload | 每请求H2D次数 | 尺寸分布 |
|---|---|---|---|---|
| legacy | 3 | 288MiB | 18432 | {"16384": 18432} |
| batch | 3 | 288MiB | 4 | {"75497472": 4} |

## 原生缓存对照与容量压力

两个不同8192-token公共前缀交替访问，每条输入16384/输出16，并发1，各模式30个相同请求。两个前缀占576MiB，加当前请求8K suffix至少864MiB，超过相同的768MiB GPU KV预算。独立fresh服务分别运行：GPU APC、vLLM native CPU offload（CLI size1.5）、KV-Fabric CPU batch（约1.5GiB host）、KV-Fabric io_uring。各先prime两个前缀、4条交替完整请求预热；保留GPU缓存自然驱逐，不强制reset。比较的是实际工作集/替换/缓存层级，不是GPU内常驻命中的理想速度。四组按上述顺序整组运行，未做交替重复，因此频率/温度顺序效应仍在。

| 方案 | n/ID一致 | TTFT P50/P95 | TTOT P50/P95 | QPS | token来源（30请求累计） |
|---|---|---|---|---|---|
| gpu_apc | 30/30 | 4155.335/4159.393 | 5007.793/5011.934 | 0.1993 | {"external_kv_transfer": 0, "local_cache_hit": 162720, "local_compute": 328800} |
| native_cpu_offload | 30/30 | 3254.985/3267.605 | 4112.315/4129.360 | 0.2429 | {"external_kv_transfer": 83040, "local_cache_hit": 162720, "local_compute": 245760} |
| kvfabric_cpu_batch | 30/30 | 3300.687/3308.108 | 4150.404/4158.240 | 0.2407 | {"external_kv_transfer": 245760, "local_cache_hit": 0, "local_compute": 245760} |
| kvfabric_disk_uring | 30/30 | 3744.793/3767.225 | 4597.938/4623.043 | 0.2146 | {"external_kv_transfer": 245760, "local_cache_hit": 0, "local_compute": 245760} |

此工作负载TTFT P50最低为 `native_cpu_offload`（3254.985ms）；不声称KV-Fabric在所有缓存基线上最快。GPU APC或原生offload的快路径有较少协议成本，KV-Fabric的工程价值还包括独立缓存服务、Worker生命周期、校验/故障处理和可切换存储路径。是否值得该成本要结合本表真实命中来源与部署需求。

## 缓存服务持续运行时重启Worker

独立 `kvf-cache-service` 使用io_uring私有1GiB文件，页576KiB、depth16、4 I/O workers、1 write worker、8 lanes、threaded completion。producer发布8192 tokens后退出；同一个服务保持运行。依次启动consumer-1和consumer-2独立vLLM进程，禁用保存，checkpoint命名空间固定，关闭GPU APC。服务boot ID跨三次Worker生命周期不变，两个consumer没有新增写入，30个测量请求逐个命中8192且输出ID与主矩阵参考一致。

每个consumer先记录“启动后第一条请求”（没有Qwen热身），再做两次完整请求预热，随后测15条。表中常规TTFT/TTOT排除模型启动；“Worker启动→首token”另含模型加载/服务准备，不能把它说成毫秒级重启。首条请求另做输出ID验收，两次均通过；30样本是后续稳态请求，不含这两条首请求。

| consumer | n/ID一致 | 稳态TTFT P50/P95 | 稳态TTOT P50/P95 | QPS | 启动→ready s | 首请求TTFT ms | Worker启动→首token s |
|---|---|---|---|---|---|---|---|
| consumer-1 | 15/15 | 3503.482/4864.090 | 4351.364/5711.286 | 0.2245 | 17.022 | 3577.152 | 20.600 |
| consumer-2 | 15/15 | 3508.916/5324.454 | 4358.585/6177.374 | 0.2234 | 16.274 | 3569.454 | 19.844 |

这里测试的是缓存服务存活、模型Worker重启后的复用，不是缓存服务崩溃/冷重启后恢复目录，也不是两台机器。

## io_uring：匹配工作量后的存储消融

同一16K/8K/16/C1、BF16、16KiB layer records、O_DIRECT、owned缓冲、相同30份提示，额外测 `io_depth=1`，3次完整预热。下表depth4和POSIX来自交替主矩阵，depth1为随后单组运行；保留P99异常值，不能给出逐轮成对因果置信区间。

| 路径 | TTFT P50/P95 | TTOT P50/P95 | QPS | fetch P50/P95 | load总计 P50/P95 |
|---|---|---|---|---|---|
| direct-posix / depth4 | 3614.226/3623.666 | 4454.739/4466.720 | 0.2245 | 383.793/397.342 | 414.273/427.754 |
| direct-uring-fixed / depth1 | 4695.318/4751.577 | 5547.432/5606.573 | 0.1787 | 1432.260/1477.631 | 1464.582/1508.818 |
| direct-uring-fixed / depth4 | 3711.560/3723.468 | 4554.785/4568.035 | 0.2196 | 479.738/486.350 | 511.349/518.033 |

当前uring深度4相对深度1，QPS增加22.90%，TTFT P50降低20.95%。但当前并行POSIX路径仍比uring深度4更快，不能沿用历史串行磁盘基线的提升比例。这里的收益依据是并发深度/路径选择；仅调用io_uring并不保证更低端到端延迟。

### 冷文件扫描与页缓存驻留

同一系统UMIS NVMe/ext4私有160MiB文件，确定性数据、1MiB块、QD1、顺序读、30轮旋转三路径，90个窗口/14400 I/O。无额外完整预热；文件创建/O_DIRECT写入/fsync在计时外。每窗口仅对该私有文件fadvise DONTNEED，mincore确认读前驻留0；计时完整160MiB扫描，读后核对全部数据。没有全局drop_caches。固定CPU2，以进程CPU时间/wall报告平均核数；每路径4800条逐I/O延迟算P50/P95/P99。

| 路径 | MiB/s（总payload/总wall） | I/O P50/P95/P99 µs | 平均CPU核数 | 读后page cache MiB（min/max） | 验证窗口 |
|---|---|---|---|---|---|
| buffered_pread | 1516.214 | 647.552/751.847/844.949 | 0.463 | 160/160 | 30 |
| direct_pread | 2495.290 | 404.038/434.815/457.873 | 0.193 | 0/0 | 30 |
| uring_fixed | 2642.976 | 381.262/410.105/432.995 | 0.154 | 0/0 | 30 |

buffered_pread走page cache再拷到用户缓冲；direct_pread是同步O_DIRECT；uring是registered buffer＋fixed file的O_DIRECT。本实验三者都分配同样160MiB用户验证缓冲，证明的是该文件页缓存驻留差异和该扫描的CPU/吞吐，不能直接等同生产服务总RSS减少160MiB。窗口CSV上传；14400条逐I/O原样本保留在本机，摘要分位数从这些样本计算。

## CUDA纯kernel与真实NVMe→GPU就绪

### gather/scatter单kernel

生产 `kvf_cuda_gather/scatter`，随机物理page ID，128页×36层×每层16KiB=72MiB payload。10次预热、每方向30次CUDA event计时，无显式L2驱逐；输入GPU packed缓冲、block/layer元数据预先准备，H2D/D2H及最终全72MiB验收都在计时外。每方向末次结果逐字节核对，60个计时样本不冒充60次独立回读校验。逻辑GiB/s只计payload一遍，不等于读写总DRAM带宽，也不是PCIe吞吐。

| 方向 | n | kernel P50/P95/P99 ms | 逻辑GiB/s@P50 |
|---|---|---|---|
| scatter | 30 | 0.761600/0.772096/0.772096 | 92.322 |
| gather | 30 | 0.751616/0.759808/0.760832 | 93.548 |

NCU另以 `--cache-control all --clock-control none --launch-count 1` 采集冷cache计数，profiler重放时延不混入上述30样本。实际DRAM占峰值/occupancy和读写计数如下，不能把它们与热kernel计时拼成一个测量：

| kernel | DRAM% | active warps% | GPU时间/单位 | 读/写（原计数单位） |
|---|---|---|---|---|
| ncu-gather_kv_pages | 89.880297 | 91.287177 | 677.600000 us | 75.525888Mbyte/60.777856Mbyte |
| ncu-scatter_kv_pages | 90.060351 | 91.208688 | 677.056000 us | 75.530880Mbyte/60.927872Mbyte |

### SPDK直连专用Samsung盘→host DMA→GPU

沿用补测报告的 Samsung MZVLQ512HALU-00000、512110190592B、PCIe0000:07:00.0、VFIO/IOMMU组16，系统UMIS盘未解绑。SPDK27.01-pre/4828014，DPDK25.11，实际PCIe NVMe bdev `Samsungn1`，不是Malloc/AIO。只调用读取API：offset1GiB起、128MiB专用区域，前16MiB、512KiB块、QD32，3次预热/30次测量；本次未切内核驱动、未写裸盘。数据区域当前全0，可能有设备零页/FTL行为，不能据此声明预处理后的整盘峰值或随机业务性能；全0也不能识别块重排。

32个SPDK DMA host buffers均成功 `cudaHostRegister`，无额外CPU staging memcpy。数据路径为 **NVMe DMA到host buffer→CPU CRC32C→cudaMemcpyAsync H2D→stream同步**，不是GPUDirect Storage/RDMA。wall包含NVMe排队/读取、CRC、H2D及同步；分配/注册、参考读入和计时后的全16MiB D2H验证在外。CUDA event跨度还可能含host等待，不能当作纯DMA时间。

30/30数据验收通过。完整128MiB测试区读后SHA256仍为 `254bcc3fc4f27172636df4bf32de9f107f620d559b20d760197e452b97453917`，与测试前完全一致。SPDK可选IDENTIFY管理命令曾返回INVALID FIELD告警，读取数据面和CRC/完整数据核对均成功，未回退存储后端；原告警日志保留。

| n | GPU就绪wall P50/P95/P99 ms | CRC P50/P95 ms | 进程CPU P50/P95 ms | 平均核数（含poller） | MiB/s（总payload/总wall） | CPU staging |
|---|---|---|---|---|---|---|
| 30 | 7.632/7.683/7.691 | 0.964/1.218 | 9.100/9.394 | 1.166 | 2095.651 | 0 copies |

同盘SPDK vs io_uring的匹配4/128/1024KiB、QD1/32、吞吐/P50/P95/CPU只读对照见硬件补测报告。本节只有SPDK→GPU管线，没有同次io_uring→GPU管线，不能用两份不同边界的数字声称端到端倍数。

## TCP服务三种I/O模型的请求指标

生产nano-vllm服务，stories15M FP32，同一自然语言输入、输出32、greedy/ignore_eos、前缀缓存关闭，CPU线程1；CPU/CUDA分别测Reactor/Proactor/NtyCo。并发1/4/8，每窗口3个串行完整预热，2轮×15请求，第二轮反向后端/并发顺序；540/540请求完成。TTFT包含TCP建连/发送/排队/首DELTA，TTOT到DONE后EOF。协议不暴露token ID，因此仅报告540条输出文本bytes一致和每条32个DELTA；另有CPU/GPU CLI `--ids`参考，不能把文本验收声称为远端token-ID验收。服务的单模型Worker串行处理，增加客户端并发主要增加排队，不是GPU连续批处理扩展性结论。

| 设备 | 后端 | 并发 | n | TTFT P50/P95 | TTOT P50/P95 | QPS | 输出tokens/s |
|---|---|---|---|---|---|---|---|
| cpu | reactor | 1 | 30 | 106.098/144.060 | 233.123/275.750 | 4.176 | 133.636 |
| cpu | reactor | 4 | 30 | 794.352/954.170 | 919.124/1100.217 | 4.155 | 132.973 |
| cpu | reactor | 8 | 30 | 1711.285/1823.752 | 1836.789/1949.000 | 4.178 | 133.700 |
| cpu | proactor | 1 | 30 | 153.174/180.344 | 279.186/399.920 | 3.303 | 105.706 |
| cpu | proactor | 4 | 30 | 809.445/1020.407 | 937.342/1154.844 | 4.064 | 130.059 |
| cpu | proactor | 8 | 30 | 1736.874/1808.644 | 1864.353/1934.141 | 4.161 | 133.143 |
| cpu | ntyco | 1 | 30 | 107.389/181.288 | 234.458/391.992 | 3.709 | 118.691 |
| cpu | ntyco | 4 | 30 | 796.901/839.304 | 923.248/971.448 | 4.229 | 135.316 |
| cpu | ntyco | 8 | 30 | 1719.411/1848.458 | 1847.216/1975.219 | 4.071 | 130.268 |
| cuda | reactor | 1 | 30 | 11.050/12.246 | 26.251/28.985 | 37.398 | 1196.747 |
| cuda | reactor | 4 | 30 | 88.637/91.749 | 103.803/107.971 | 37.721 | 1207.084 |
| cuda | reactor | 8 | 30 | 192.590/199.790 | 207.740/215.992 | 37.655 | 1204.955 |
| cuda | proactor | 1 | 30 | 11.027/11.175 | 26.966/27.517 | 37.192 | 1190.135 |
| cuda | proactor | 4 | 30 | 88.503/92.445 | 103.651/108.845 | 37.538 | 1201.209 |
| cuda | proactor | 8 | 30 | 192.827/200.522 | 208.134/216.756 | 37.519 | 1200.604 |
| cuda | ntyco | 1 | 30 | 11.060/11.380 | 26.545/27.623 | 37.233 | 1191.441 |
| cuda | ntyco | 4 | 30 | 90.112/92.587 | 105.546/108.929 | 37.390 | 1196.483 |
| cuda | ntyco | 8 | 30 | 191.866/198.634 | 207.057/214.111 | 38.022 | 1216.694 |

小模型TCP与Qwen3B HTTP workload不同；WarpInfer另一份报告使用FP16 C API边界，也不能直接比较这些QPS宣称引擎优劣。此处证明三I/O模型都能实际生成并记录排队和完整请求指标，不能由此推导百万连接吞吐。

## 复现命令

`RUN`为仓库外路径。模型先核对上文hash；使用兼容vLLM虚拟环境，不覆盖系统Python。结果目录独占新建，重复实验换目录避免混样。源码折叠块保存为同名文件；先创建build/logs/results目录。

```bash
export RUN=/path/to/external-run
export SRC="$RUN/src/kv-fabric"
export QWEN_MODEL=/path/to/Qwen2.5-3B-Instruct
export VENV_BIN=/path/to/vllm-venv/bin
export PATH="$VENV_BIN:$PATH"
cmake -S "$SRC" -B "$RUN/build/kvf-all" -DCMAKE_BUILD_TYPE=Release -DMINIINFER_WITH_CUDA=ON -DNANO_WITH_CUDA=ON -DMINIINFER_WITH_URING=ON -DMINIINFER_WITH_SPDK=ON -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89
cmake --build "$RUN/build/kvf-all" -j3
ctest --test-dir "$RUN/build/kvf-all" --output-on-failure
cmake -S "$SRC" -B "$RUN/resume-metrics/build/kvf-cuda-posix" -DCMAKE_BUILD_TYPE=Release -DMINIINFER_WITH_CUDA=ON -DNANO_WITH_CUDA=ON -DMINIINFER_WITH_URING=OFF -DMINIINFER_WITH_SPDK=OFF -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89
cmake --build "$RUN/resume-metrics/build/kvf-cuda-posix" --target kvf_vllm -j3
python3 "$RUN/resume-metrics/run_qwen_guarded.py"
python3 "$RUN/resume-metrics/run_io_depth_guarded.py"
python3 "$RUN/resume-metrics/run_capacity_guarded.py"
python3 "$RUN/resume-metrics/run_restart_guarded.py"
# 先复制connector并仅应用后面的保存上限diff，再运行旧路径诊断
python3 "$RUN/resume-metrics/run_ablation_guarded.py"
```

上面是分项入口，后面的profile/TCP/存储入口也按需选择，不能重复写入同一结果目录。实测的完整顺序由 `post_pipeline.py` 管理：先运行 `run_qwen_guarded.py`，随后运行 `post_pipeline.py`，它会等待主矩阵结束、按顺序执行17阶段并写post-manifest。完整流水线要求具备上文确认过的专用Samsung区域、硬件补测helper/前快照及stories/260K权重；缺硬件的复现应仅选择可用入口，不生成“全通过”标记。

所有GPU实验串行。Qwen guard继承WarpInfer audit guard的snapshot/descendant检查，实验目录需有相同生产SHA的WarpInfer clone（仅使用guard，不把Qwen计为WarpInfer测试）。主矩阵510请求约46分钟。

```bash
nvcc -O3 -lineinfo -arch=sm_89 -I "$SRC/include" "$RUN/resume-metrics/kvf_pack_kernel.cu" -L "$RUN/build/kvf-all/src/integration" -lkvf_vllm -Xlinker -rpath -Xlinker "$RUN/build/kvf-all/src/integration" -o "$RUN/resume-metrics/build/kvf_pack_kernel"
KVF_CUDA_RAW_CSV="$RUN/resume-metrics/results/pack-kernel-samples.csv" "$RUN/resume-metrics/build/kvf_pack_kernel" vector
for K in gather_kv_pages scatter_kv_pages; do
 ncu --metrics dram__throughput.avg.pct_of_peak_sustained_elapsed,dram__bytes_read.sum,dram__bytes_write.sum,sm__warps_active.avg.pct_of_peak_sustained_active,gpu__time_duration.sum --cache-control all --clock-control none --kernel-name "regex:$K" --launch-count 1 --export "$RUN/resume-metrics/results/ncu-$K" "$RUN/resume-metrics/build/kvf_pack_kernel" vector
done
cc -O3 -UNDEBUG "$RUN/resume-metrics/page_cache_bench.c" -luring -o "$RUN/resume-metrics/build/page_cache_bench"
"$RUN/resume-metrics/build/page_cache_bench" "$RUN/resume-metrics/results/private-page-cache.bin" "$RUN/resume-metrics/results/page-cache-io-samples.csv"
python3 "$RUN/resume-metrics/tcp_matrix.py"
```

SPDK helper要求已确认的专用只读区域、正确PCIe bdev配置和测试前快照，不能照搬设备地址到未知盘。本文helper只读取1GiB偏移处前16MiB；另读完整128MiB区域核对hash。设备配置及只读快照helper见硬件补测。

```bash
cc -O3 -UNDEBUG -I "$SRC/include" -I "$SRC/src/worker" -I/usr/local/cuda/include "$RUN/resume-metrics/spdk_gpu_read.c" -L "$RUN/build/kvf-all/src/integration" -lkvf_vllm -Wl,-rpath,"$RUN/build/kvf-all/src/integration" -L/usr/local/cuda/lib64 -Wl,-rpath,/usr/local/cuda/lib64 -lcudart -o "$RUN/resume-metrics/build/spdk_gpu_read"
"$RUN/resume-metrics/build/spdk_gpu_read" "$SAFE_REGION_BEFORE_SNAPSHOT"
# NSYS_TMPDIR在仓库外；Profiler时延不进入主表
for MODE in legacy batch; do
 nsys profile --trace=cuda,nvtx,osrt --sample=none --cpuctxsw=none --trace-fork-before-exec=true --capture-range=cudaProfilerApi --capture-range-end=stop --output "$RUN/resume-metrics/results/qwen-profile-$MODE/trace" python3 "$RUN/resume-metrics/run_profile_guarded.py" "$MODE"
 nsys export --type=sqlite --output "$RUN/resume-metrics/results/qwen-profile-$MODE/trace.sqlite" "$RUN/resume-metrics/results/qwen-profile-$MODE/trace.nsys-rep"
done
python3 "$RUN/resume-metrics/analyze_results.py"
python3 "$RUN/resume-metrics/analyze_storage.py"
python3 "$RUN/resume-metrics/analyze_profiles.py"
python3 "$RUN/resume-metrics/validate_evidence.py"
```

## 失败、回退和结论范围

主矩阵无生成/加载/保存failure和抢占；47次后台save skipped明确保留，不能当作持久化成功。旧路径保存上限差异、Graph单独收益不稳定、当前POSIX快于uring深度4，以及NVMe可选管理命令告警均保留。没有删除慢样本/最大值，也没有用历史成绩替换本次数字。构建/CTest/sanitizer/故障注入的既有失败与修复记录见原主报告。

已测单机独立进程、CPU/CUDA、io_uring真实fixed O_DIRECT文件、真实SPDK PCIe NVMe只读、Linux Soft-RoCE（此前补测）、单GPU CUDA IPC。**本机1 GPU、GPUDirectRDMASupported=0，无第二主机/物理HCA：双机物理RDMA、GPUDirect RDMA、真实多GPU未测，分进程不能代替这些硬件路径。** 本次Qwen缓存服务使用loopback TCP，不声称Qwen走Soft-RoCE。此前Soft-RoCE测量显式禁止TCP回退并逐byte验收，环境/MTU/吞吐见硬件补测，不与物理RDMA混用。

## 脱敏数据索引

逐请求文件保留配置、轮次、时延、输出hash与验证结果；窗口文件保留次序、wall、完成数、命中、错误和后台保存跳过量。每I/O原日志、Nsight/NCU原始文件、权重、裸盘快照和带进程信息的遥测只留在本机。

| CSV | SHA256 |
|---|---|
| [qwen-summary.csv](ubuntu-native-2026-11-30-serving/qwen-summary.csv) | a1c90b02ef28b5df17386db537fb2af0afa01c7b746bd8e0177f21de4a02706d |
| [qwen-requests.csv](ubuntu-native-2026-11-30-serving/qwen-requests.csv) | af9b1df2c34ca55a4a3df334449ac97ed7fe3532aee066adc87102663588633d |
| [qwen-windows.csv](ubuntu-native-2026-11-30-serving/qwen-windows.csv) | dd4c7ac006be83c8a4d3ae3bfd3f9f1fe18975320d1df602fd1a7afa1c5e07c3 |
| [qwen-capacity-summary.csv](ubuntu-native-2026-11-30-serving/qwen-capacity-summary.csv) | dc64d459e607d70fb359d9c905f83a953b8e006b0ed6eb51868f3c7a500f5dd4 |
| [qwen-capacity-requests.csv](ubuntu-native-2026-11-30-serving/qwen-capacity-requests.csv) | 8d173cbdb6b1e5635a5084c845402e941b2ce29bf46067c419872d9704382f89 |
| [qwen-restart-summary.csv](ubuntu-native-2026-11-30-serving/qwen-restart-summary.csv) | 6dbd5ba8fad51ecbe44c2d582c99a37033fbe0edcb2f4348f80c4258f10fb143 |
| [qwen-restart-requests.csv](ubuntu-native-2026-11-30-serving/qwen-restart-requests.csv) | 43f0a59bcbc533b1b14571bc9eda7fb867de464bf1ff75cb14e8f4c5ca638246 |
| [qwen-ablation-capped-summary.csv](ubuntu-native-2026-11-30-serving/qwen-ablation-capped-summary.csv) | 698824abbd081cc801a1981772a609924e265c7f10221ed189bafa00e4b0f716 |
| [qwen-ablation-capped-requests.csv](ubuntu-native-2026-11-30-serving/qwen-ablation-capped-requests.csv) | 00e252b980e4b475b0fb79741ee119e677bb2a0d5a721ab62df787a41446a319 |
| [qwen-uring-depth1-summary.csv](ubuntu-native-2026-11-30-serving/qwen-uring-depth1-summary.csv) | 1a105a516c31f4d29e86a87bb7d55008c88c315403f35414fef272f2f61a0f3d |
| [qwen-uring-depth1-requests.csv](ubuntu-native-2026-11-30-serving/qwen-uring-depth1-requests.csv) | 1097a9105753e45ea17d479c8bcd4843a9777caaaa992563dbf597d0bec41471 |
| [tcp-summary.csv](ubuntu-native-2026-11-30-serving/tcp-summary.csv) | 8b3f1b06be6055c37d56d786748de2fa481d11c53430c577bd3859e069e1a81b |
| [tcp-requests.csv](ubuntu-native-2026-11-30-serving/tcp-requests.csv) | 16c51166fe86f4dd5a72108c99f8c50b490671795ba3f833be56642e2c4f96b1 |
| [tcp-windows.csv](ubuntu-native-2026-11-30-serving/tcp-windows.csv) | 73e0d878e79c00b5a6c839c74f78beef61cfd27ebb94d599f3507c853a55e1ae |
| [nsys-copy-counts.csv](ubuntu-native-2026-11-30-serving/nsys-copy-counts.csv) | 0cb10ab145f0f485a258de82f4ff9a713c9fb9f92ff046ff87b67ea6956867d8 |
| [ncu-pack.csv](ubuntu-native-2026-11-30-serving/ncu-pack.csv) | a7dcb880d96110646a4dcd86edaa0aadf81701f644cffc79d9deb42b2ca75f5e |
| [pack-kernel-summary.csv](ubuntu-native-2026-11-30-serving/pack-kernel-summary.csv) | 050760b04bf91211f59bfe2ebc73e814b88a771d50e17aef9526a63e3e4e5488 |
| [page-cache-windows.csv](ubuntu-native-2026-11-30-serving/page-cache-windows.csv) | 2381e346f884c18070ebcf5345049ae688d856247c979fe26474c3ec65a0bf45 |
| [page-cache-summary.csv](ubuntu-native-2026-11-30-serving/page-cache-summary.csv) | 93224fa57d3f44044fe7850c9c4f0ceef9ebb767c60006c0a492d6be563247b0 |
| [spdk-gpu-read-samples.csv](ubuntu-native-2026-11-30-serving/spdk-gpu-read-samples.csv) | 160e9279983056fbc739daf613a50d1feaf6f8b124b35409f314ceab71f42a32 |
| [spdk-gpu-read-summary.csv](ubuntu-native-2026-11-30-serving/spdk-gpu-read-summary.csv) | a94204b2e776072fff6b2c62851ed0042513416274f9d671ae7dc347b9c5cd7a |
| [pack-kernel-samples.csv](ubuntu-native-2026-11-30-serving/pack-kernel-samples.csv) | d0d6de0034c2e9ba075caa66045408a6d6bab08dd1361600d99f867ff4e818d0 |

## 仅用于匹配保存量的诊断diff

将生产 `integrations/vllm/kvfabric_vllm` 复制到 `$RUN/resume-metrics/ablation-vllm/kvfabric_vllm` 后应用；没有提交生产修复。

```diff
--- production/connector.py
+++ external-diagnostic/connector.py
@@ -482,8 +482,11 @@
         with gpu_sync_allowed():
             for item in saves:
                 ids, hashes = self._bridge.chain(item.tokens)
-                for start in range(0, len(item.blocks), self._bridge.window):
-                    blocks = item.blocks[start:start + self._bridge.window]
+                limit = len(item.blocks)
+                if self._save_prefix_pages:
+                    limit = min(limit, max(0, self._save_prefix_pages - item.first))
+                for start in range(0, limit, self._bridge.window):
+                    blocks = item.blocks[start:min(start + self._bridge.window, limit)]
                     with nvtx.annotate("kvfabric.d2h"):
                         for i, block in enumerate(blocks):
                             for layer, src in enumerate(self._tensors):
```

## 仓库外复现实验源码

下面折叠块提供实验 helper；它们直接链接/调用被测生产库，未修改生产算法。Python 里的模型和 venv 路径改为环境变量，其余实验逻辑与实测版本相同。`RUN` 为仓库外实验根目录，脚本放在 `$RUN/resume-metrics/`，仓库在 `$RUN/src/`，构建在 `$RUN/build/`。原实测 helper 的 SHA256 一并列出。

<details><summary>metrics_common.py（原实测 SHA256 4f82204b1a3ddd66e1e070c31a7aa22211af92c821d84b7be0486c8da85a1727）</summary>

```python
import json,time,hashlib,urllib.request
HTTP=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def generate(url,ids,new):
 body=json.dumps(dict(model='kvf-bench',prompt=ids,max_tokens=new,temperature=0,ignore_eos=True,seed=123,stream=True,return_token_ids=True,stream_options=dict(include_usage=True))).encode()
 req=urllib.request.Request(url+'/v1/completions',body,{'Content-Type':'application/json'})
 stamps=[];chunks=[];output=[];request_id=None;start=time.monotonic_ns()
 with HTTP.open(req,timeout=240) as response:
  for line in response:
   if not line.startswith(b'data: ') or line.startswith(b'data: [DONE]'):continue
   event=json.loads(line[6:]);request_id=event.get('id',request_id)
   for choice in event.get('choices',[]):
    tokens=choice.get('token_ids') or []
    if tokens:stamps.append(time.monotonic_ns());chunks.append(len(tokens));output.extend(tokens)
 end=time.monotonic_ns()
 assert len(output)==new,(request_id,len(output),new)
 return dict(request_id=request_id,prompt_tokens=len(ids),output_tokens=new,output_ids=output,prompt_sha256=hashlib.sha256(json.dumps(ids,separators=(',',':')).encode()).hexdigest(),start_ns=start,first_ns=stamps[0],last_ns=stamps[-1],end_ns=end,ttft_ms=(stamps[0]-start)/1e6,ttlt_ms=(stamps[-1]-start)/1e6,ttot_ms=(end-start)/1e6,tpot_ms=(stamps[-1]-stamps[0])/(new-1)/1e6 if new>1 else None,itl_chunk_ms=[(b-a)/1e6 for a,b in zip(stamps,stamps[1:])],output_chunk_sizes=chunks)
```

</details>

<details><summary>qwen_matrix.py（原实测 SHA256 7d220c91336be67c662e9c74fe96f195b86c2db6e41e0db0897607c4de58cc04）</summary>

```python
import sys,os,json,time,random,hashlib,traceback,re,math
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
R=Path(__file__).resolve().parent;SRC=R.parent/'src/kv-fabric';BUILD=R.parent/'build/kvf-all'
sys.path.insert(0,str(SRC/'scripts'))
from bench_vllm_kv import server,directory,kvfabric_config,read_events,wait_kvf_idle,wait_kvf_publication,reset_gpu_cache,get,token_sources
from metrics_common import generate
OUT=R/'results/qwen-matrix';OUT.mkdir(exist_ok=False)
MODEL=os.environ["QWEN_MODEL"]
CASES=[(4096,2048,32,1),(4096,2048,32,2),(4096,2048,32,4),(16384,8192,16,1),(16384,8192,16,2)]
MODES=['recompute','cpu_legacy','cpu_batch','disk_posix','disk_uring']
workload={}
for length,shared,new,c in CASES:
 key=f'i{length}-s{shared}-o{new}-c{c}';rng=random.Random(123+length*100000+shared+c*10000000000)
 prefix=[100+rng.randrange(20000) for _ in range(shared)]
 prompts=[prefix+[100+rng.randrange(20000) for _ in range(length-shared)] for _ in range(30)]
 warm=[prefix+[100+rng.randrange(20000) for _ in range(length-shared)] for _ in range(3)]
 workload[key]=dict(input=length,shared=shared,output=new,concurrency=c,prefix=prefix,prompts=prompts,warm=warm)
(OUT/'workload.json').write_text(json.dumps(workload))
STATE={};ALL=[];CELLS=[]
def write(path,x):path.write_text(json.dumps(x,indent=2)+'\n')
def request(url,ids,new):
 try:return dict(status='complete',**generate(url,ids,new))
 except Exception as e:return dict(status='failed',error=repr(e),prompt_tokens=len(ids),output_tokens=0)
def preemptions(text):
 return sum(float(line.split()[-1]) for line in text.splitlines() if line.startswith('vllm:num_preemptions_total'))
for round in [1,2]:
 modes=MODES if round==1 else list(reversed(MODES))
 for mode in modes:
  folder=OUT/f'r{round}-{mode}';folder.mkdir();tag=folder.name
  STATE[tag]=dict(status='running');write(OUT/'status.json',STATE);print('START',tag,flush=True)
  try:
   with ExitStack() as stack:
    options=['--no-enable-prefix-caching'];events=folder/'kvfabric.jsonl'
    if mode!='recompute':
     addr=stack.enter_context(directory(BUILD/'bin/kvfabricd',folder/'directory.log',3000))
     build=R/'build/kvf-cuda-posix' if mode=='disk_posix' else BUILD
     extra=dict(library=str(build/'src/integration/libkvf_vllm.so'),control=addr,cache_pages=2730,load_timeout_ms=30000,lookup_timeout_ms=3000,metrics_file=str(events),cuda_batch=mode!='cpu_legacy',save_prefix_tokens=8192)
     if mode.startswith('disk_'):
      disk=folder/'private-disk';disk.mkdir();extra['disk_dir']=str(disk)
     options+=kvfabric_config(extra)
    env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2',MAX_JOBS='2',KVF_PERF_TRACE='1')
    url=stack.enter_context(server(MODEL,folder/'vllm.log',16416,805306368,4,options,env))
    assert request(url,[100+i%20000 for i in range(64)],4)['status']=='complete'
    selected=list(workload.items()) if round==1 else list(reversed(list(workload.items())))
    if mode in ['cpu_legacy','disk_posix']:selected=[(k,v) for k,v in selected if v['input']==16384 and v['concurrency']==1]
    for key,w in selected:
     target=folder/key;target.mkdir();print('CELL',tag,key,flush=True)
     prime=request(url,w['prefix'],2);assert prime['status']=='complete',prime
     if mode!='recompute':wait_kvf_publication(events,prime['request_id'],w['shared']);wait_kvf_idle(events)
     for ids in w['warm']:
      warm=request(url,ids,w['output']);assert warm['status']=='complete',warm
      if mode!='recompute':wait_kvf_idle(events)
     reset_gpu_cache(url)
     before_text=get(url+'/metrics').decode();(target/'metrics-before.txt').write_text(before_text)
     before=token_sources(before_text);event_count=len(read_events(events))
     prompts=w['prompts'][(round-1)*15:round*15]
     begin=time.monotonic_ns()
     with ThreadPoolExecutor(max_workers=w['concurrency']) as pool:rows=list(pool.map(lambda ids:request(url,ids,w['output']),prompts))
     end=time.monotonic_ns();drain=time.monotonic_ns()
     if mode!='recompute':wait_kvf_idle(events)
     drain=(time.monotonic_ns()-drain)/1e9
     after_text=get(url+'/metrics').decode();(target/'metrics-after.txt').write_text(after_text)
     after=token_sources(after_text);source={k:v-before.get(k,0) for k,v in after.items()}
     measured_events=read_events(events)[event_count:]
     for index,row in enumerate(rows):
      row.update(round=round,mode=mode,case=key,index=(round-1)*15+index,input_tokens=w['input'],shared_offered=w['shared'],concurrency=w['concurrency'])
      if row['status']=='complete':
       own=[e for e in measured_events if e.get('request_id','').startswith(row['request_id']+'-')]
       row['external_hit_tokens_events']=sum(e.get('tokens',0) for e in own if e['event']=='hit')
       row['load_failures']=sum(e['event']=='load_failure' for e in own)
       row['output_sha256']=hashlib.sha256(json.dumps(row['output_ids'],separators=(',',':')).encode()).hexdigest()
      ALL.append(row)
     write(target/'requests.json',rows)
     good=[x for x in rows if x['status']=='complete'];wall=(end-begin)/1e9
     cell=dict(round=round,mode=mode,case=key,input_tokens=w['input'],shared_offered=w['shared'],output_tokens=w['output'],concurrency=w['concurrency'],attempted=15,completed=len(good),failed=15-len(good),wall_s=wall,qps=len(good)/wall,output_tokens_s=sum(x['output_tokens'] for x in good)/wall,drain_after_window_s=drain,token_sources=source,preemptions=preemptions(after_text)-preemptions(before_text),load_failures=sum(e['event']=='load_failure' for e in measured_events),save_failures=sum(e['event']=='save_failure' for e in measured_events),save_skipped=sum(e['event']=='save_skipped' for e in measured_events),io_mode=next((e['io_mode'] for e in read_events(events) if e['event']=='backend'),None),multi_token_chunks=sum(n>1 for x in good for n in x['output_chunk_sizes']))
     if mode=='disk_posix':assert cell['io_mode']=='direct-posix',cell
     if mode=='disk_uring':assert cell['io_mode']=='direct-uring-fixed',cell
     write(target/'cell.json',cell);CELLS.append(cell);write(OUT/'cells.json',CELLS);write(OUT/'requests.json',ALL)
     print('RESULT',tag,key,'QPS',cell['qps'],'complete',len(good),'hits',sum(x.get('external_hit_tokens_events',0) for x in good),'load_errors',cell['load_failures'],flush=True)
   STATE[tag]=dict(status='complete')
  except Exception as e:
   STATE[tag]=dict(status='failed',error=repr(e));(folder/'failure.txt').write_text(traceback.format_exc());print('FAILED',tag,repr(e),flush=True)
  write(OUT/'status.json',STATE)
reference={(x['case'],x['prompt_sha256']):x['output_ids'] for x in ALL if x['mode']=='recompute' and x['status']=='complete'}
verified=0;mismatch=[];unverified=[]
for x in ALL:
 if x['status']!='complete':continue
 key=(x['case'],x['prompt_sha256']);expected=reference.get(key)
 x['token_ids_verified']=expected is not None and x['output_ids']==expected
 if expected is None:unverified.append([x['mode'],x['case'],x['index']])
 elif x['output_ids']!=expected:mismatch.append([x['mode'],x['case'],x['index']])
 else:verified+=1
write(OUT/'requests.json',ALL);write(OUT/'correctness.json',dict(completed=sum(x['status']=='complete' for x in ALL),attempted=len(ALL),verified=verified,mismatches=mismatch,unverified=unverified))
print('FINISHED',len(ALL),'requests',verified,'verified',len(mismatch),'mismatches',len(unverified),'unverified',flush=True)
```

</details>

<details><summary>io_depth_matrix.py（原实测 SHA256 cae2570c1c16ddef0a6578630e106042fdfe4a7f631778e948bcd36af07e456e）</summary>

```python
import sys,os,json,time,hashlib
from pathlib import Path
from contextlib import ExitStack
R=Path(__file__).resolve().parent;SRC=R.parent/'src/kv-fabric';B=R.parent/'build/kvf-all'
sys.path.insert(0,str(SRC/'scripts'))
from bench_vllm_kv import server,directory,kvfabric_config,wait_kvf_idle,wait_kvf_publication,read_events,get,token_sources
from metrics_common import generate
OUT=R/'results/qwen-uring-depth1';OUT.mkdir(exist_ok=False)
work=json.loads((R/'results/qwen-matrix/workload.json').read_text())['i16384-s8192-o16-c1']
refs={x['prompt_sha256']:x['output_ids'] for x in json.loads((R/'results/qwen-matrix/requests.json').read_text()) if x['mode']=='recompute' and x['status']=='complete'}
model=os.environ["QWEN_MODEL"]
(OUT/'private-disk').mkdir()
with ExitStack() as stack:
 addr=stack.enter_context(directory(B/'bin/kvfabricd',OUT/'directory.log',3000));events=OUT/'kvfabric.jsonl'
 options=['--no-enable-prefix-caching',*kvfabric_config(dict(library=str(B/'src/integration/libkvf_vllm.so'),control=addr,cache_pages=2730,load_timeout_ms=30000,lookup_timeout_ms=3000,metrics_file=str(events),cuda_batch=True,save_prefix_tokens=8192,io_depth=1,disk_dir=str(OUT/'private-disk')))]
 env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2',KVF_PERF_TRACE='1',PYTHONPATH=str(SRC/'integrations/vllm'))
 url=stack.enter_context(server(model,OUT/'vllm.log',16416,805306368,4,options,env))
 generate(url,[100+i for i in range(64)],4);x=generate(url,work['prefix'],2);wait_kvf_publication(events,x['request_id'],8192);wait_kvf_idle(events)
 for ids in work['warm']:generate(url,ids,16);wait_kvf_idle(events)
 before=get(url+'/metrics').decode();(OUT/'metrics-before.txt').write_text(before);rows=[];begin=time.monotonic_ns()
 for index,ids in enumerate(work['prompts']):
  x=generate(url,ids,16);assert x['output_ids']==refs[x['prompt_sha256']];x.update(mode='disk_uring_depth1',index=index,token_ids_verified=True,status='complete');rows.append(x);(OUT/'requests.json').write_text(json.dumps(rows,indent=2));print('REQUEST uring depth1',index+1,'verified',flush=True)
 end=time.monotonic_ns();wait_kvf_idle(events);after=get(url+'/metrics').decode();(OUT/'metrics-after.txt').write_text(after);ev=read_events(events)
 for x in rows:
  own=[e for e in ev if e.get('request_id','').startswith(x['request_id']+'-')]
  x['external_hit_tokens_events']=sum(e.get('tokens',0) for e in own if e['event']=='hit');x['stored_tokens_events']=sum(e.get('tokens',0) for e in own if e['event']=='stored')
  assert x['external_hit_tokens_events']==8192
  assert x['stored_tokens_events']<=8192
 wall=(end-begin)/1e9;(OUT/'requests.json').write_text(json.dumps(rows,indent=2));(OUT/'cell.json').write_text(json.dumps(dict(attempted=30,completed=30,failed=0,wall_s=wall,qps=30/wall,output_tokens_s=480/wall,load_failures=sum(e['event']=='load_failure' for e in ev),save_failures=sum(e['event']=='save_failure' for e in ev),io_depth=1,io_mode=next((e['io_mode'] for e in ev if e['event']=='backend'),None)),indent=2))
print('FINISHED uring depth1 ablation 30 requests',flush=True)
```

</details>

<details><summary>capacity_matrix.py（原实测 SHA256 ba8247a8f5dab5a34d5f704902152ea640b9fd9b923424ffd82fb48b545f9a7c）</summary>

```python
import sys,os,json,time,hashlib,traceback
from pathlib import Path
from contextlib import ExitStack
R=Path(__file__).resolve().parent;SRC=R.parent/'src/kv-fabric';B=R.parent/'build/kvf-all'
sys.path.insert(0,str(SRC/'scripts'))
from bench_vllm_kv import server,directory,kvfabric_config,read_events,wait_kvf_idle,wait_kvf_publication,get,token_sources
from metrics_common import generate
OUT=R/'results/qwen-capacity';OUT.mkdir(exist_ok=False)
source=R/'results/qwen-matrix';work=json.loads((source/'workload.json').read_text())
cases=[work['i16384-s8192-o16-c1'],work['i16384-s8192-o16-c2']]
prompts=[cases[i%2]['prompts'][i//2] for i in range(30)]
references={x['prompt_sha256']:x['output_ids'] for x in json.loads((source/'requests.json').read_text()) if x['mode']=='recompute' and x['status']=='complete'}
MODEL=os.environ["QWEN_MODEL"]
ALL=[];CELLS=[];STATUS={}
def write(p,x):p.write_text(json.dumps(x,indent=2))
write(OUT/'workload.json',dict(input_tokens=16384,output_tokens=16,concurrency=1,shared_prefixes=2,prefix_tokens=8192,unique_prefix_bytes=603979776,active_suffix_bytes=301989888,gpu_kv_budget_bytes=805306368,prompts=prompts))
for mode in ['gpu_apc','native_cpu_offload','kvfabric_cpu_batch','kvfabric_disk_uring']:
 folder=OUT/mode;folder.mkdir();STATUS[mode]='running';write(OUT/'status.json',STATUS);print('START capacity',mode,flush=True)
 try:
  with ExitStack() as stack:
   events=folder/'kvfabric.jsonl'
   if mode=='gpu_apc':options=['--enable-prefix-caching']
   elif mode=='native_cpu_offload':options=['--enable-prefix-caching','--kv-offloading-backend','native','--kv-offloading-size','1.5']
   else:
    addr=stack.enter_context(directory(B/'bin/kvfabricd',folder/'directory.log',3000))
    extra=dict(library=str(B/'src/integration/libkvf_vllm.so'),control=addr,cache_pages=2730,load_timeout_ms=30000,lookup_timeout_ms=3000,metrics_file=str(events),cuda_batch=True,save_prefix_tokens=8192)
    if mode.endswith('uring'):
     disk=folder/'private-disk';disk.mkdir();extra['disk_dir']=str(disk)
    options=['--no-enable-prefix-caching',*kvfabric_config(extra)]
   env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2',MAX_JOBS='2',KVF_PERF_TRACE='1')
   url=stack.enter_context(server(MODEL,folder/'vllm.log',16416,805306368,4,options,env))
   generate(url,[100+i for i in range(64)],4)
   for w in cases:
    prime=generate(url,w['prefix'],2)
    if mode.startswith('kvfabric'):wait_kvf_publication(events,prime['request_id'],8192);wait_kvf_idle(events)
   for i in range(4):
    generate(url,cases[i%2]['warm'][i//2],16)
    if mode.startswith('kvfabric'):wait_kvf_idle(events)
   time.sleep(1);before_text=get(url+'/metrics').decode();(folder/'metrics-before.txt').write_text(before_text);before=token_sources(before_text)
   count=len(read_events(events));rows=[];begin=time.monotonic_ns()
   for i,ids in enumerate(prompts):
    try:
     x=generate(url,ids,16);x.update(status='complete',mode=mode,index=i,prefix_group=i%2)
     x['token_ids_verified']=x['output_ids']==references.get(x['prompt_sha256']);x['output_sha256']=hashlib.sha256(json.dumps(x['output_ids'],separators=(',',':')).encode()).hexdigest()
    except Exception as e:x=dict(status='failed',mode=mode,index=i,prefix_group=i%2,error=repr(e))
    rows.append(x);ALL.append(x);write(folder/'requests.json',rows);print('REQUEST capacity',mode,i+1,x['status'],flush=True)
   end=time.monotonic_ns()
   if mode.startswith('kvfabric'):wait_kvf_idle(events)
   after_text=get(url+'/metrics').decode();(folder/'metrics-after.txt').write_text(after_text);after=token_sources(after_text)
   new=read_events(events)[count:]
   for x in rows:
    if x['status']=='complete':x['external_hit_tokens_events']=sum(e.get('tokens',0) for e in new if e['event']=='hit' and e.get('request_id','').startswith(x['request_id']+'-'))
   good=[x for x in rows if x['status']=='complete'];wall=(end-begin)/1e9
   cell=dict(mode=mode,attempted=30,completed=len(good),failed=30-len(good),wall_s=wall,qps=len(good)/wall,output_tokens_s=16*len(good)/wall,token_sources={k:v-before.get(k,0) for k,v in after.items()},load_failures=sum(e['event']=='load_failure' for e in new),save_failures=sum(e['event']=='save_failure' for e in new),io_mode=next((e['io_mode'] for e in read_events(events) if e['event']=='backend'),None))
   CELLS.append(cell);write(folder/'requests.json',rows);write(folder/'cell.json',cell);write(OUT/'requests.json',ALL);write(OUT/'cells.json',CELLS)
  STATUS[mode]='complete'
 except Exception as e:STATUS[mode]=repr(e);(folder/'failure.txt').write_text(traceback.format_exc());print('FAILED capacity',mode,repr(e),flush=True)
 write(OUT/'status.json',STATUS)
print('FINISHED capacity',len(ALL),'requests',flush=True)
```

</details>

<details><summary>restart_matrix.py（原实测 SHA256 f78f2e66f9393603161caa982c58d1509c7bcc778754b3d22d174fe9b7ae0be2）</summary>

```python
import sys,os,json,time,subprocess,select,hashlib,traceback
from pathlib import Path
R=Path(__file__).resolve().parent;SRC=R.parent/'src/kv-fabric';B=R.parent/'build/kvf-all'
sys.path[:0]=[str(SRC/'scripts'),str(SRC/'integrations/vllm')]
from bench_vllm_kv import server,kvfabric_config,wait_kvf_idle,wait_kvf_publication,read_events,get,token_sources
from kvfabric_vllm.bridge import Bridge,Spec
from metrics_common import generate
OUT=R/'results/qwen-restart';OUT.mkdir(exist_ok=False)
W=json.loads((R/'results/qwen-matrix/workload.json').read_text())['i16384-s8192-o16-c1']
reference={x['prompt_sha256']:x['output_ids'] for x in json.loads((R/'results/qwen-matrix/requests.json').read_text()) if x['mode']=='recompute' and x['status']=='complete'}
MODEL=os.environ["QWEN_MODEL"]
lib=str(B/'src/integration/libkvf_vllm.so');cmd=[str(B/'bin/kvf-cache-service'),'--backend','uring','--target',str(OUT/'private-kv.bin'),'--listen','127.0.0.1:0','--page-bytes','589824','--capacity','1073741824','--depth','16','--lanes','8','--io-workers','4','--write-workers','1','--completion-mode','threaded']
log=(OUT/'service.stdout').open('w');err=(OUT/'service.stderr').open('w');service=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=err,text=True)
probe=None;results={}
try:
 endpoint=None;deadline=time.monotonic()+30
 while time.monotonic()<deadline:
  if select.select([service.stdout],[],[],1)[0]:
   line=service.stdout.readline();log.write(line);log.flush()
   if line.startswith('READY '):endpoint=line.split()[1];break
   if not line:break
 assert endpoint,'shared service failed startup'
 probe=Bridge(lib,Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),dict(endpoint=endpoint))
 first=probe.store.stats();boot=first['boot']
 for role in ['producer','consumer-1','consumer-2']:
  folder=OUT/role;folder.mkdir();events=folder/'kvfabric.jsonl';before=probe.store.stats();print('START restart',role,flush=True)
  extra=dict(library=lib,checkpoint_id='qwen2.5-3b-bf16-67347b23-a40d941d',shared_store=dict(endpoint=endpoint,timeout_ms=5000),cuda_batch=True,lookup_timeout_ms=5000,load_timeout_ms=30000,save_prefix_tokens=8192,disable_save=role!='producer',metrics_file=str(events))
  options=['--no-enable-prefix-caching',*kvfabric_config(extra)]
  env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2',MAX_JOBS='2',KVF_PERF_TRACE='1')
  worker_start_ns=time.monotonic_ns();first_after_restart=None
  with server(MODEL,folder/'vllm.log',16416,805306368,4,options,env) as url:
   startup_to_ready_s=(time.monotonic_ns()-worker_start_ns)/1e9
   if role=='producer':
    x=generate(url,W['prefix'],2);wait_kvf_publication(events,x['request_id'],8192);wait_kvf_idle(events);rows=[x];wall=None;sources={}
   else:
    offset=0 if role=='consumer-1' else 15
    first_after_restart=generate(url,W['prompts'][offset],16)
    assert first_after_restart['output_ids']==reference[first_after_restart['prompt_sha256']]
    first_after_restart['token_ids_verified']=True
    for ids in W['warm'][:2]:generate(url,ids,16)
    before_text=get(url+'/metrics').decode();(folder/'metrics-before.txt').write_text(before_text);base=token_sources(before_text)
    offset=0 if role=='consumer-1' else 15;rows=[];begin=time.monotonic_ns()
    for index,ids in enumerate(W['prompts'][offset:offset+15]):
     x=generate(url,ids,16);x.update(status='complete',role=role,index=offset+index,token_ids_verified=x['output_ids']==reference.get(x['prompt_sha256']))
     assert x['token_ids_verified'];rows.append(x);(folder/'requests.json').write_text(json.dumps(rows,indent=2));print('REQUEST restart',role,index+1,'verified',flush=True)
    wall=(time.monotonic_ns()-begin)/1e9;after_text=get(url+'/metrics').decode();(folder/'metrics-after.txt').write_text(after_text);after=token_sources(after_text);sources={k:v-base.get(k,0) for k,v in after.items()}
  after=probe.store.stats();assert after['boot']==boot
  ev=read_events(events);assert not any(e['event']=='load_failure' for e in ev)
  if role!='producer':
   assert after['written_pages']==before['written_pages'],'read-only consumer published data'
   for x in rows:
    hits=sum(e.get('tokens',0) for e in ev if e['event']=='hit' and e.get('request_id','').startswith(x['request_id']+'-'))
    assert hits==8192,(role,x['index'],hits);x['external_hit_tokens_events']=hits
  results[role]=dict(role=role,requests=rows,service_before=before,service_after=after,wall_s=wall,qps=15/wall if wall else None,output_tokens_s=240/wall if wall else None,token_sources=sources,load_failures=0,service_survived_worker_exit=True,worker_startup_to_ready_s=startup_to_ready_s,first_after_restart=first_after_restart,worker_start_to_first_token_s=(first_after_restart['first_ns']-worker_start_ns)/1e9 if first_after_restart else None)
  (folder/'result.json').write_text(json.dumps(results[role],indent=2));(OUT/'results.json').write_text(json.dumps(results,indent=2));print('COMPLETE restart',role,flush=True)
 (OUT/'validation.json').write_text(json.dumps(dict(producer_exited_before_consumers=True,independent_consumers=2,verified_requests=30,prefix_tokens_per_request=8192,shared_service_boot_unchanged=True,no_consumer_writes=True,load_failures=0),indent=2))
finally:
 if probe:probe.close()
 service.terminate()
 try:service.wait(timeout=15)
 except subprocess.TimeoutExpired:service.kill();service.wait()
 log.close();err.close()
print('FINISHED restart 30 verified requests; same storage service survived 3 Workers',flush=True)
```

</details>

<details><summary>ablation_matrix.py（原实测 SHA256 6d21dbac6afcc0f9a22e2b29fd261af05c13f13dd7ca3cf00506736d52f0034e）</summary>

```python
import sys,os,json,time,hashlib
from pathlib import Path
from contextlib import ExitStack
R=Path(__file__).resolve().parent;SRC=R.parent/'src/kv-fabric';B=R.parent/'build/kvf-all'
sys.path.insert(0,str(SRC/'scripts'))
from bench_vllm_kv import server,directory,kvfabric_config,wait_kvf_idle,wait_kvf_publication,read_events,get,token_sources
from metrics_common import generate
OUT=R/'results/qwen-ablation-capped';OUT.mkdir(exist_ok=False)
work=json.loads((R/'results/qwen-matrix/workload.json').read_text())['i16384-s8192-o16-c1']
refs={x['prompt_sha256']:x['output_ids'] for x in json.loads((R/'results/qwen-matrix/requests.json').read_text()) if x['mode']=='recompute' and x['status']=='complete'}
model=os.environ["QWEN_MODEL"]
with ExitStack() as stack:
 addr=stack.enter_context(directory(B/'bin/kvfabricd',OUT/'directory.log',3000));events=OUT/'kvfabric.jsonl'
 options=['--no-enable-prefix-caching',*kvfabric_config(dict(library=str(B/'src/integration/libkvf_vllm.so'),control=addr,cache_pages=2730,load_timeout_ms=30000,lookup_timeout_ms=3000,metrics_file=str(events),cuda_batch=False,save_prefix_tokens=8192))]
 env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2',KVF_PERF_TRACE='1',PYTHONPATH=str(R/'ablation-vllm'))
 url=stack.enter_context(server(model,OUT/'vllm.log',16416,805306368,4,options,env))
 generate(url,[100+i for i in range(64)],4);x=generate(url,work['prefix'],2);wait_kvf_publication(events,x['request_id'],8192);wait_kvf_idle(events)
 for ids in work['warm']:generate(url,ids,16);wait_kvf_idle(events)
 before=get(url+'/metrics').decode();(OUT/'metrics-before.txt').write_text(before);rows=[];begin=time.monotonic_ns()
 for index,ids in enumerate(work['prompts']):
  x=generate(url,ids,16);assert x['output_ids']==refs[x['prompt_sha256']];x.update(mode='cpu_legacy_capped_diagnostic',index=index,token_ids_verified=True,status='complete');rows.append(x);(OUT/'requests.json').write_text(json.dumps(rows,indent=2));print('REQUEST diagnostic capped',index+1,'verified',flush=True)
 end=time.monotonic_ns();wait_kvf_idle(events);after=get(url+'/metrics').decode();(OUT/'metrics-after.txt').write_text(after);ev=read_events(events)
 for x in rows:
  own=[e for e in ev if e.get('request_id','').startswith(x['request_id']+'-')]
  x['external_hit_tokens_events']=sum(e.get('tokens',0) for e in own if e['event']=='hit');x['stored_tokens_events']=sum(e.get('tokens',0) for e in own if e['event']=='stored')
  assert x['external_hit_tokens_events']==8192
  assert x['stored_tokens_events']<=8192
 wall=(end-begin)/1e9;(OUT/'requests.json').write_text(json.dumps(rows,indent=2));(OUT/'cell.json').write_text(json.dumps(dict(attempted=30,completed=30,failed=0,wall_s=wall,qps=30/wall,output_tokens_s=480/wall,load_failures=sum(e['event']=='load_failure' for e in ev),save_failures=sum(e['event']=='save_failure' for e in ev),diagnostic_connector_sha256=hashlib.sha256((R/'ablation-vllm/kvfabric_vllm/connector.py').read_bytes()).hexdigest()),indent=2))
print('FINISHED matched-volume legacy diagnostic 30 requests',flush=True)
```

</details>

<details><summary>qwen_profile.py（原实测 SHA256 8d3627bca668193f3309be9b6f93080e3ca6f4885dc40732eb26868f4a9cd699）</summary>

```python
import sys,os,json,urllib.request
from pathlib import Path
from contextlib import ExitStack
import nvtx
R=Path(__file__).resolve().parent;SRC=R.parent/'src/kv-fabric';B=R.parent/'build/kvf-all'
sys.path.insert(0,str(SRC/'scripts'))
from bench_vllm_kv import server,directory,kvfabric_config,wait_kvf_idle,wait_kvf_publication,reset_gpu_cache,read_events,HTTP
from metrics_common import generate
mode=sys.argv[1];assert mode in ['legacy','batch'];OUT=R/'results'/('qwen-profile-'+mode);OUT.mkdir(exist_ok=True)
work=json.loads((R/'results/qwen-matrix/workload.json').read_text())['i16384-s8192-o16-c1']
reference={x['prompt_sha256']:x['output_ids'] for x in json.loads((R/'results/qwen-matrix/requests.json').read_text()) if x['mode']=='recompute' and x['status']=='complete'}
model=os.environ["QWEN_MODEL"]
with ExitStack() as stack:
 addr=stack.enter_context(directory(B/'bin/kvfabricd',OUT/'directory.log',3000));events=OUT/'kvfabric.jsonl'
 options=['--no-enable-prefix-caching',*kvfabric_config(dict(library=str(B/'src/integration/libkvf_vllm.so'),control=addr,cache_pages=2730,load_timeout_ms=30000,lookup_timeout_ms=3000,metrics_file=str(events),cuda_batch=mode=='batch',save_prefix_tokens=8192)),'--profiler-config','{"profiler":"cuda"}']
 env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2',KVF_PERF_TRACE='1')
 if mode=='legacy':env['PYTHONPATH']=str(R/'ablation-vllm')
 url=stack.enter_context(server(model,OUT/'vllm.log',16416,805306368,4,options,env))
 generate(url,[100+i for i in range(64)],4);prime=generate(url,work['prefix'],2);wait_kvf_publication(events,prime['request_id'],8192);wait_kvf_idle(events)
 generate(url,work['warm'][0],16);wait_kvf_idle(events);reset_gpu_cache(url)
 with HTTP.open(urllib.request.Request(url+'/start_profile',method='POST'),timeout=30):pass
 rows=[]
 for i,ids in enumerate(work['prompts'][:3]):
  with nvtx.annotate('resume.measured.'+str(i)):x=generate(url,ids,16)
  assert x['output_ids']==reference[x['prompt_sha256']];rows.append(x)
 with HTTP.open(urllib.request.Request(url+'/stop_profile',method='POST'),timeout=30):pass
 wait_kvf_idle(events);(OUT/'requests.json').write_text(json.dumps(rows,indent=2));print('PROFILE',mode,'3 requests token IDs matched',flush=True)
```

</details>

<details><summary>tcp_matrix.py（原实测 SHA256 450946d9ef1ba159e3abe59d3728d0462138404b4dc187ba9b1d9e46b992e571）</summary>

```python
import sys,os,json,time,re,socket,struct,hashlib,subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
R=Path(__file__).resolve().parent;SRC=R.parent/'src/kv-fabric';B=R.parent/'build/kvf-all'
sys.path.insert(0,str(SRC/'tests/nanovllm'))
from test_remote_inference import Child,exact
OUT=R/'results/tcp-matrix';OUT.mkdir(exist_ok=False)
PROMPT='The quick brown fox jumps over the lazy dog. Once upon a time, a little girl found a beautiful flower.'
MODEL=R.parent/'weights/stories15m/stories15M.bin';TOK=MODEL.parent/'tokenizer.bin'
ENV=dict(os.environ,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
ALL=[];CELLS=[];STATUS={}
def write(p,x):p.write_text(json.dumps(x,indent=2))
def call(endpoint):
 begin=time.monotonic_ns();stamps=[];pieces=[]
 try:
  host,port=endpoint.rsplit(':',1)
  with socket.create_connection((host,int(port)),timeout=90) as sock:
   data=PROMPT.encode();sock.sendall(struct.pack('!IB',len(data)+1,1)+data)
   while True:
    n,kind=struct.unpack('!IB',exact(sock,5));payload=exact(sock,n-1)
    if kind==2:
     if payload:stamps.append(time.monotonic_ns());pieces.append(payload)
    elif kind==3:
     assert not payload;assert sock.recv(1)==b'';break
    else:raise RuntimeError((kind,payload))
  end=time.monotonic_ns();assert stamps
  return dict(status='complete',start_ns=begin,first_ns=stamps[0],last_ns=stamps[-1],end_ns=end,ttft_ms=(stamps[0]-begin)/1e6,ttlt_ms=(stamps[-1]-begin)/1e6,ttot_ms=(end-begin)/1e6,tpot_ms=(stamps[-1]-stamps[0])/max(len(stamps)-1,1)/1e6,itl_ms=[(b-a)/1e6 for a,b in zip(stamps,stamps[1:])],emitted_token_frames=len(pieces),output_bytes_sha256=hashlib.sha256(b''.join(pieces)).hexdigest(),output_hex=b''.join(pieces).hex())
 except Exception as e:return dict(status='failed',error=repr(e))
reference=None
for device in ['cpu','cuda']:
 base=[str(B/'bin/nanovllm'),str(MODEL),'-z',str(TOK),'--device',device,'-n','32','-t','0','--ignore-eos','--no-cache','--batch','8','--budget','32']
 ref=subprocess.run([*base,'--ids','-i',PROMPT],capture_output=True,text=True,env=ENV,check=True)
 ids=list(map(int,ref.stdout.split(']',1)[1].split()));assert len(ids)==32 and 1 not in ids and 2 not in ids,ids
 (OUT/(device+'-reference-ids.txt')).write_text(ref.stdout)
 (OUT/(device+'-reference.log')).write_text(ref.stderr)
 for round in [1,2]:
  backends=['reactor','proactor','ntyco'] if round==1 else ['ntyco','proactor','reactor']
  for backend in backends:
   folder=OUT/f'{device}-r{round}-{backend}';folder.mkdir();print('START',folder.name,flush=True)
   command=[*base,'--tcp-listen','127.0.0.1:0','--tcp-backend',backend,'--trace']
   try:
    with Child(command,directory=True,env=ENV) as server:
     for c in ([1,4,8] if round==1 else [8,4,1]):
      for _ in range(3):assert call(server.endpoint)['status']=='complete'
      begin=time.monotonic_ns()
      with ThreadPoolExecutor(max_workers=c) as pool:a=list(pool.map(lambda _:call(server.endpoint),range(15)))
      end=time.monotonic_ns()
      for index,x in enumerate(a):
       x.update(device=device,round=round,backend=backend,concurrency=c,index=(round-1)*15+index,output_tokens=32)
       if x['status']=='complete':
        if reference is None:reference=x['output_hex']
        x['output_text_verified']=x['output_hex']==reference
        assert x['emitted_token_frames']==32 and x['output_text_verified'],x
       ALL.append(x)
      good=[x for x in a if x['status']=='complete'];wall=(end-begin)/1e9
      cell=dict(device=device,round=round,backend=backend,concurrency=c,attempted=15,completed=len(good),failed=15-len(good),wall_s=wall,qps=len(good)/wall,output_tokens_s=32*len(good)/wall)
      CELLS.append(cell);write(folder/f'c{c}-requests.json',a);write(folder/f'c{c}-cell.json',cell)
      write(OUT/'requests.json',ALL);write(OUT/'cells.json',CELLS);print('RESULT',folder.name,c,'QPS',cell['qps'],'complete',len(good),flush=True)
     (folder/'server.log').write_text(os.pread(server.errors.fileno(),os.fstat(server.errors.fileno()).st_size,0).decode(errors='replace'))
    STATUS[folder.name]='complete'
   except Exception as e:
    STATUS[folder.name]=repr(e);print('FAILED',folder.name,repr(e),flush=True)
   write(OUT/'status.json',STATUS)
print('FINISHED',len(ALL),'requests',flush=True)
```

</details>

<details><summary>kvf_pack_kernel.cu（原实测 SHA256 23e88d4ae39ee65327f37d9bd010886823f6fef99cf2ae9a135bd72f72ea2a60）</summary>

```cpp
#include "kvfabric/vllm_kv_cuda.h"
#include <cuda_runtime.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <numeric>
#include <random>
#include <string_view>
#include <vector>

static void check(cudaError_t status) {
    if (status != cudaSuccess) {
        std::fprintf(stderr, "%s\n", cudaGetErrorString(status));
        std::exit(1);
    }
}

int main(int argc, char **argv) {
    constexpr unsigned pages = 128, layers = 36, side_bytes = 8192, physical_pages = 256;
    constexpr size_t layer_bytes = 2 * side_bytes;
    constexpr size_t page_bytes = layers * layer_bytes;
    constexpr size_t bytes = pages * page_bytes;
    const std::string_view requested = argc == 2 ? argv[1] : "all";
    if (requested != "all" && requested != "dma" && requested != "segments" && requested != "vector") {
        std::fprintf(stderr, "usage: kvf_cuda_bench [all|dma|segments|vector]\n");
        return 2;
    }
    FILE *raw = nullptr;
    if (const char *path = std::getenv("KVF_CUDA_RAW_CSV")) {
        raw = std::fopen(path, "w");
        if (!raw) { std::perror(path); return 1; }
        std::fputs("mode,direction,sample,payload_bytes,kernel_launch_count,elapsed_ms\n", raw);
    }
    unsigned char *input, *output, *packed, *src, *dst;
    kvf_cuda_layer *device_layers;
    int32_t *device_ids;
    cudaStream_t stream;
    cudaEvent_t start, stop;
    check(cudaMallocHost(&input, bytes));
    check(cudaMallocHost(&output, bytes));
    check(cudaMalloc(&packed, bytes));
    check(cudaMalloc(&src, physical_pages * page_bytes));
    check(cudaMalloc(&dst, physical_pages * page_bytes));
    check(cudaMalloc(&device_layers, 2 * layers * sizeof(*device_layers)));
    check(cudaMalloc(&device_ids, pages * sizeof(*device_ids)));
    check(cudaStreamCreateWithFlags(&stream, cudaStreamNonBlocking));
    check(cudaEventCreate(&start));
    check(cudaEventCreate(&stop));

    std::vector<int32_t> blocks(physical_pages);
    std::iota(blocks.begin(), blocks.end(), 0);
    std::mt19937 random(734);
    std::shuffle(blocks.begin(), blocks.end(), random);
    std::vector<kvf_cuda_layer> table(2 * layers);
    for (unsigned l = 0; l < layers; ++l) {
        table[l] = {src + l * layer_bytes, page_bytes, side_bytes, 512, 256};
        table[l + layers] = {dst + l * layer_bytes, page_bytes, side_bytes, 512, 256};
    }
    check(cudaMemcpy(device_ids, blocks.data(), pages * sizeof(*device_ids), cudaMemcpyHostToDevice));
    check(cudaMemcpy(device_layers, table.data(), table.size() * sizeof(*device_layers), cudaMemcpyHostToDevice));
    for (size_t i = 0; i < bytes; ++i)
        input[i] = static_cast<unsigned char>((i / side_bytes) ^ (i / 31) ^ (i / 65535));
    for (unsigned p = 0; p < pages; ++p)
        check(cudaMemcpy(src + blocks[p] * page_bytes, input + p * page_bytes, page_bytes, cudaMemcpyHostToDevice));

    check(cudaMemcpy(packed,input,bytes,cudaMemcpyHostToDevice));
    for (std::string_view mode : {"dma", "segments", "vector"}) {
        if (requested != "all" && requested != mode)
            continue;
        auto transfer = [&](bool upload) {
            if (mode == "dma") {
                check(upload ? cudaMemcpyAsync(dst, input, bytes, cudaMemcpyHostToDevice, stream)
                             : cudaMemcpyAsync(output, dst, bytes, cudaMemcpyDeviceToHost, stream));
                return;
            }
            if (mode == "segments") {
                for (unsigned p = 0; p < pages; ++p)
                    for (unsigned l = 0; l < layers; ++l) {
                        size_t offset = l * layer_bytes;
                        check(upload ? cudaMemcpyAsync(dst + blocks[p] * page_bytes + offset,
                                                        input + p * page_bytes + offset, layer_bytes,
                                                        cudaMemcpyHostToDevice, stream)
                                     : cudaMemcpyAsync(output + p * page_bytes + offset,
                                                        src + blocks[p] * page_bytes + offset, layer_bytes,
                                                        cudaMemcpyDeviceToHost, stream));
                    }
                return;
            }
            if (upload) {
                /* packed input is prepared before timing */
                check(kvf_cuda_scatter(device_layers + layers, device_ids, pages, layers,
                                      16, 2, 256, packed, stream));
            } else {
                check(kvf_cuda_gather(device_layers, device_ids, pages, layers, 16, 2, 256, packed, stream));
                /* D2H verification happens outside timing */
            }
        };
        for (bool upload : {true, false}) {
            for (unsigned i = 0; i < 10; ++i) {
                transfer(upload);
                check(cudaStreamSynchronize(stream));
            }
            std::vector<float> samples;
            for (unsigned i = 0; i < 30; ++i) {
                check(cudaEventRecord(start, stream));
                transfer(upload);
                check(cudaEventRecord(stop, stream));
                check(cudaEventSynchronize(stop));
                float ms;
                check(cudaEventElapsedTime(&ms, start, stop));
                samples.push_back(ms);
                if (raw) std::fprintf(raw, "%s,%s,%u,%zu,%u,%.6f\n", mode.data(),
                    upload ? "scatter" : "gather", i, bytes, mode == "vector" ? 1 : 0, ms);
            }
            std::sort(samples.begin(), samples.end());
            float ms = samples[samples.size() / 2];
            if (upload) {
                for (unsigned p = 0; p < pages; ++p) {
                    const auto index = mode == "dma" ? p : blocks[p];
                    check(cudaMemcpy(output + p * page_bytes, dst + index * page_bytes,
                                     page_bytes, cudaMemcpyDeviceToHost));
                }
            }
            if (!upload) check(cudaMemcpy(output,packed,bytes,cudaMemcpyDeviceToHost));
            if (std::memcmp(input, output, bytes)) {
                std::fprintf(stderr, "%s %s byte mismatch\n", mode.data(), upload ? "H2D" : "D2H");
                return 1;
            }
            std::printf("%s,%s,%u,%zu,%.4f,%.3f\n", mode.data(), upload ? "H2D" : "D2H",
                        mode == "segments" ? pages * layers : 1, bytes, ms, bytes / (ms * 1e-3 * (1ull << 30)));
        }
    }
    check(cudaEventDestroy(stop));
    check(cudaEventDestroy(start));
    check(cudaStreamDestroy(stream));
    check(cudaFree(device_ids));
    check(cudaFree(device_layers));
    check(cudaFree(dst));
    check(cudaFree(src));
    check(cudaFree(packed));
    check(cudaFreeHost(output));
    check(cudaFreeHost(input));
    if (raw && std::fclose(raw)) { std::perror("CUDA raw CSV close"); return 1; }
}
```

</details>

<details><summary>page_cache_bench.c（原实测 SHA256 e032702a6c16ffb70701c3c120254d0e66cdee146323c94862ddd93d40ef753b）</summary>

```c
#define _GNU_SOURCE
#include <liburing.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <sched.h>
#include <time.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <assert.h>
enum{BYTES=160*1024*1024,BLOCK=1024*1024,IOS=160};
static uint64_t ns(clockid_t clock){struct timespec t;clock_gettime(clock,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static size_t resident(int fd){size_t pages=BYTES/4096;unsigned char v[BYTES/4096];void *m=mmap(NULL,BYTES,PROT_READ,MAP_SHARED,fd,0);assert(m!=MAP_FAILED);assert(!mincore(m,BYTES,v));size_t n=0;for(size_t i=0;i<pages;i++)n+=!!(v[i]&1);assert(!munmap(m,BYTES));return n*4096;}
static int compare(const void *a,const void *b){uint64_t x=*(const uint64_t*)a,y=*(const uint64_t*)b;return (x>y)-(x<y);}
int main(int argc,char **argv){
 assert(argc==3);cpu_set_t cpus;CPU_ZERO(&cpus);CPU_SET(2,&cpus);assert(!sched_setaffinity(0,sizeof(cpus),&cpus));
 unsigned char *data;assert(!posix_memalign((void**)&data,4096,BYTES));unsigned char expected[4096];for(unsigned i=0;i<4096;i++)expected[i]=(unsigned char)((i*61u)^(i>>8));
 for(size_t i=0;i<BYTES;i+=4096)memcpy(data+i,expected,4096);
 int init=open(argv[1],O_CREAT|O_EXCL|O_RDWR|O_DIRECT|O_CLOEXEC,0600);assert(init>=0);
 for(unsigned i=0;i<IOS;i++)assert(pwrite(init,data+i*BLOCK,BLOCK,(off_t)i*BLOCK)==BLOCK);
 assert(!fsync(init));assert(!close(init));FILE *raw=fopen(argv[2],"wx");assert(raw);fputs("round,position,mode,io,latency_ns\n",raw);
 puts("round,position,mode,payload_bytes,block_bytes,qd,wall_ns,cpu_ns,throughput_MiB_s,before_cache_bytes,after_cache_bytes,p50_io_us,p95_io_us,verified_bytes");
 const char *names[]={"buffered_pread","direct_pread","uring_fixed"};
 for(unsigned round=0;round<30;round++)for(unsigned position=0;position<3;position++){
  unsigned mode=(round+position)%3;int fd=open(argv[1],O_RDONLY|O_CLOEXEC|(mode?O_DIRECT:0));assert(fd>=0);
  assert(!posix_fadvise(fd,0,BYTES,POSIX_FADV_DONTNEED));size_t before=resident(fd);for(unsigned i=0;before&&i<200;i++){usleep(5000);before=resident(fd);}assert(!before);
  struct io_uring ring;if(mode==2){assert(!io_uring_queue_init(1,&ring,0));struct iovec v={data,BYTES};assert(!io_uring_register_buffers(&ring,&v,1));assert(!io_uring_register_files(&ring,&fd,1));}
  uint64_t latency[IOS];uint64_t cpu=ns(CLOCK_PROCESS_CPUTIME_ID),begin=ns(CLOCK_MONOTONIC);
  for(unsigned i=0;i<IOS;i++){
   uint64_t a=ns(CLOCK_MONOTONIC);if(mode<2)assert(pread(fd,data+i*BLOCK,BLOCK,(off_t)i*BLOCK)==BLOCK);
   else{struct io_uring_sqe *sqe=io_uring_get_sqe(&ring);assert(sqe);io_uring_prep_read_fixed(sqe,0,data+i*BLOCK,BLOCK,(off_t)i*BLOCK,0);sqe->flags|=IOSQE_FIXED_FILE;assert(io_uring_submit_and_wait(&ring,1)>0);struct io_uring_cqe *cqe;assert(!io_uring_peek_cqe(&ring,&cqe));assert(cqe->res==BLOCK);io_uring_cqe_seen(&ring,cqe);}
   latency[i]=ns(CLOCK_MONOTONIC)-a;
  }
  uint64_t wall=ns(CLOCK_MONOTONIC)-begin;cpu=ns(CLOCK_PROCESS_CPUTIME_ID)-cpu;size_t after=resident(fd);
  for(size_t i=0;i<BYTES;i+=4096)assert(!memcmp(data+i,expected,4096));
  for(unsigned i=0;i<IOS;i++)fprintf(raw,"%u,%u,%s,%u,%llu\n",round+1,position+1,names[mode],i,(unsigned long long)latency[i]);fflush(raw);
  qsort(latency,IOS,sizeof(uint64_t),compare);
  printf("%u,%u,%s,%d,%d,1,%llu,%llu,%.9g,%zu,%zu,%.6f,%.6f,%d\n",round+1,position+1,names[mode],BYTES,BLOCK,(unsigned long long)wall,(unsigned long long)cpu,160e9/wall,before,after,latency[79]/1e3,latency[151]/1e3,BYTES);fflush(stdout);
  if(mode==2)io_uring_queue_exit(&ring);assert(!close(fd));
 }
 assert(!fclose(raw));free(data);assert(!unlink(argv[1]));return 0;
}
```

</details>

<details><summary>spdk_gpu_read.c（原实测 SHA256 59e1088cb8f81f4e813a93505ec63611cc8eec41bac69ff6c0b066e1112fe9f5）</summary>

```c
#define _POSIX_C_SOURCE 200809L
#include "spdk_bridge.h"
#include "kvfabric/kvfabric.h"
#include <cuda_runtime_api.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <assert.h>
enum{N=32,BLOCK=524288,TOTAL=N*BLOCK};
static uint64_t ns(clockid_t clock){struct timespec t;clock_gettime(clock,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
#define MI(x) do{mi_status status=(x);if(status!=MI_OK){fprintf(stderr,"%s failed %d\n",#x,status);exit(1);}}while(0)
#define CU(x) do{cudaError_t status=(x);if(status!=cudaSuccess){fprintf(stderr,"%s: %s\n",#x,cudaGetErrorString(status));exit(1);}}while(0)
int main(int argc,char **argv){
 assert(argc==2);unsigned char *reference=malloc(TOTAL),*actual=malloc(TOTAL);assert(reference&&actual);FILE *f=fopen(argv[1],"rb");assert(f&&fread(reference,1,TOTAL,f)==TOTAL);fclose(f);
 CU(cudaSetDevice(0));mi_spdk_device *device=NULL;
 MI(mi_spdk_open_ex((mi_spdk_config){.json_config="/etc/kvfabric/spdk-samsung.json",.bdev_name="Samsungn1",.reactor_mask="0x4",.offset_bytes=1073741824,.capacity_bytes=134217728,.iova_mode="va",.base_virtaddr=UINT64_C(0x1000000000)},(mi_spdk_options){.queue_depth=N,.buffer_count=N,.submit_batch=N,.max_transfer_bytes=BLOCK},&device));
 void *buffers[N];size_t bytes=0;assert(mi_spdk_dma_buffers(device,buffers,N,&bytes)==N && bytes==BLOCK);
 int registered=0;cudaError_t registration=cudaSuccess;
 for(int i=0;i<N;i++){registration=cudaHostRegister(buffers[i],BLOCK,cudaHostRegisterDefault);if(registration!=cudaSuccess)break;registered++;}
 unsigned char *stage=NULL;int fallback=registered!=N;
 if(fallback){for(int i=0;i<registered;i++)CU(cudaHostUnregister(buffers[i]));registered=0;cudaGetLastError();CU(cudaMallocHost((void**)&stage,TOTAL));}
 fprintf(stderr,"direct_registered_spdk_dma=%d fallback_pinned_staging=%d registration_status=%s\n",!fallback,fallback,cudaGetErrorString(registration));
 unsigned char *dest;CU(cudaMalloc((void**)&dest,TOTAL));cudaStream_t stream;CU(cudaStreamCreate(&stream));cudaEvent_t start,stop;CU(cudaEventCreate(&start));CU(cudaEventCreate(&stop));
 uint32_t expected[N];for(int i=0;i<N;i++)expected[i]=kvf_crc32c(reference+i*BLOCK,BLOCK);
 puts("round,payload_bytes,block_bytes,blocks,qd,wall_ns,process_cpu_ns,crc_ns,cpu_staging_ns,cuda_event_ms,direct_registered_spdk_dma,fallback_pinned_staging,verified_bytes");
 for(int round=-3;round<30;round++){
  mi_spdk_request *request[N];uint64_t crc_ns=0,copy_ns=0,cpu=ns(CLOCK_PROCESS_CPUTIME_ID),begin=ns(CLOCK_MONOTONIC);
  for(int i=0;i<N;i++)MI(mi_spdk_submit_read_buffer(device,(uint64_t)i*BLOCK,BLOCK,&request[i]));
  CU(cudaEventRecord(start,stream));
  for(int i=0;i<N;i++){
   void *data;MI(mi_spdk_wait_buffer(request[i],&data));uint64_t a=ns(CLOCK_MONOTONIC);assert(kvf_crc32c(data,BLOCK)==expected[i]);crc_ns+=ns(CLOCK_MONOTONIC)-a;
   if(fallback){a=ns(CLOCK_MONOTONIC);memcpy(stage+i*BLOCK,data,BLOCK);copy_ns+=ns(CLOCK_MONOTONIC)-a;data=stage+i*BLOCK;}
   CU(cudaMemcpyAsync(dest+i*BLOCK,data,BLOCK,cudaMemcpyHostToDevice,stream));
  }
  CU(cudaEventRecord(stop,stream));CU(cudaStreamSynchronize(stream));uint64_t end=ns(CLOCK_MONOTONIC);cpu=ns(CLOCK_PROCESS_CPUTIME_ID)-cpu;float ms;CU(cudaEventElapsedTime(&ms,start,stop));
  for(int i=0;i<N;i++)MI(mi_spdk_wait(request[i]));
  CU(cudaMemcpy(actual,dest,TOTAL,cudaMemcpyDeviceToHost));assert(!memcmp(reference,actual,TOTAL));
  if(round>=0)printf("%d,%d,%d,%d,%d,%llu,%llu,%llu,%llu,%.6f,%d,%d,%d\n",round+1,TOTAL,BLOCK,N,N,(unsigned long long)(end-begin),(unsigned long long)cpu,(unsigned long long)crc_ns,(unsigned long long)copy_ns,ms,!fallback,fallback,TOTAL);fflush(stdout);
 }
 CU(cudaStreamDestroy(stream));CU(cudaEventDestroy(start));CU(cudaEventDestroy(stop));CU(cudaFree(dest));if(stage)CU(cudaFreeHost(stage));for(int i=0;i<registered;i++)CU(cudaHostUnregister(buffers[i]));mi_spdk_close(device);free(reference);free(actual);return 0;
}
```

</details>

<details><summary>run_qwen_guarded.py（原实测 SHA256 db85a1f6af2eb2c66e245c4e10bbfb86510356b549f4f0f8af45ffc5be82a173）</summary>

```python
import os,sys,json,time,subprocess,signal
from pathlib import Path
R=Path(__file__).resolve().parent
sys.path.insert(0,str(R.parent/'src/WarpInfer/benchmarks/audit'))
from guard import snapshot,descendant
unit='codex-qwen-resume-metrics-'+str(os.getpid())
venv=Path(os.environ["VENV_BIN"])
env=dict(os.environ,PATH=str(venv)+os.pathsep+os.environ['PATH'])
first=snapshot();assert not first['compute'],'external compute workload exists'
assert first['host_memory']['MemAvailable_KiB']>=6*1024**2,'need 6 GiB available host RAM for startup'
cmd=['systemd-run','--user','--scope','--quiet','--unit',unit,'-p','MemoryMax=9G','-p','MemorySwapMax=0',str(venv/'python'),str(R/'qwen_matrix.py')]
begin=time.monotonic();child=subprocess.Popen(cmd,env=env,start_new_session=True)
try:
 with (R/'results/qwen-telemetry.jsonl').open('w') as log:
  while child.poll() is None:
   s=snapshot();s['allowed_root_pid']=child.pid;s['unit']=unit;s['elapsed_s']=time.monotonic()-begin
   for row in s['compute']:
    pid=int(row[0]);assert descendant(pid,child.pid),('external CUDA compute',pid)
    try:
     cg=next(x.split(':',2)[2] for x in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if x.startswith('0::'))
     d=Path('/sys/fs/cgroup')/cg.lstrip('/')
     s.setdefault('cgroups',{})[str(pid)]={k:(d/k).read_text().strip() for k in ['memory.current','memory.peak','memory.max','memory.swap.current','memory.swap.max','memory.events'] if (d/k).exists()}
    except OSError:pass
   log.write(json.dumps(s)+'\n');log.flush()
   assert s['host_memory']['MemAvailable_KiB']>=2*1024**2,'host available RAM below 2 GiB'
   fields=s['gpu'].split(', ')
   assert int(fields[8])-int(fields[7])>=128,'GPU free memory below 128 MiB'
   assert time.monotonic()-begin<5400,'matrix exceeded 90-minute bound'
   time.sleep(1)
 rc=child.returncode
 (R/'results/qwen-guard-status.json').write_text(json.dumps(dict(exit_code=rc,unit=unit,elapsed_s=time.monotonic()-begin,host_memory_max_gib=9,job_swap_max=0,host_available_reserve_gib=2,gpu_headroom_mib=128),indent=2))
 if rc:raise SystemExit(rc)
except BaseException:
 subprocess.run(['systemctl','--user','stop',unit+'.scope'],timeout=20,check=False)
 if child.poll() is None:
  os.killpg(child.pid,signal.SIGTERM)
  try:child.wait(timeout=5)
  except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
 raise
```

</details>

<details><summary>run_io_depth_guarded.py（原实测 SHA256 641fcfacf9f190664da505e3d910f88099c02cfdace7aeabb2dd732cd897ab0e）</summary>

```python
import os,sys,json,time,subprocess,signal
from pathlib import Path
R=Path(__file__).resolve().parent
sys.path.insert(0,str(R.parent/'src/WarpInfer/benchmarks/audit'))
from guard import snapshot,descendant
unit='codex-qwen-io-depth-'+str(os.getpid())
venv=Path(os.environ["VENV_BIN"])
env=dict(os.environ,PATH=str(venv)+os.pathsep+os.environ['PATH'])
first=snapshot();assert not first['compute'],'external compute workload exists'
assert first['host_memory']['MemAvailable_KiB']>=6*1024**2,'need 6 GiB available host RAM for startup'
cmd=['systemd-run','--user','--scope','--quiet','--unit',unit,'-p','MemoryMax=9G','-p','MemorySwapMax=0',str(venv/'python'),str(R/'io_depth_matrix.py')]
begin=time.monotonic();child=subprocess.Popen(cmd,env=env,start_new_session=True)
try:
 with (R/'results/io-depth-telemetry.jsonl').open('w') as log:
  while child.poll() is None:
   s=snapshot();s['allowed_root_pid']=child.pid;s['unit']=unit;s['elapsed_s']=time.monotonic()-begin
   for row in s['compute']:
    pid=int(row[0]);assert descendant(pid,child.pid),('external CUDA compute',pid)
    try:
     cg=next(x.split(':',2)[2] for x in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if x.startswith('0::'))
     d=Path('/sys/fs/cgroup')/cg.lstrip('/')
     s.setdefault('cgroups',{})[str(pid)]={k:(d/k).read_text().strip() for k in ['memory.current','memory.peak','memory.max','memory.swap.current','memory.swap.max','memory.events'] if (d/k).exists()}
    except OSError:pass
   log.write(json.dumps(s)+'\n');log.flush()
   assert s['host_memory']['MemAvailable_KiB']>=2*1024**2,'host available RAM below 2 GiB'
   fields=s['gpu'].split(', ')
   assert int(fields[8])-int(fields[7])>=128,'GPU free memory below 128 MiB'
   assert time.monotonic()-begin<5400,'matrix exceeded 90-minute bound'
   time.sleep(1)
 rc=child.returncode
 (R/'results/io-depth-guard-status.json').write_text(json.dumps(dict(exit_code=rc,unit=unit,elapsed_s=time.monotonic()-begin,host_memory_max_gib=9,job_swap_max=0,host_available_reserve_gib=2,gpu_headroom_mib=128),indent=2))
 if rc:raise SystemExit(rc)
except BaseException:
 subprocess.run(['systemctl','--user','stop',unit+'.scope'],timeout=20,check=False)
 if child.poll() is None:
  os.killpg(child.pid,signal.SIGTERM)
  try:child.wait(timeout=5)
  except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
 raise
```

</details>

<details><summary>run_capacity_guarded.py（原实测 SHA256 2e6761a40cf0dbdc9867265ad9679487bd47eb297bc16e12ce21dd7df683c1a3）</summary>

```python
import os,sys,json,time,subprocess,signal
from pathlib import Path
R=Path(__file__).resolve().parent
sys.path.insert(0,str(R.parent/'src/WarpInfer/benchmarks/audit'))
from guard import snapshot,descendant
unit='codex-qwen-capacity-metrics-'+str(os.getpid())
venv=Path(os.environ["VENV_BIN"])
env=dict(os.environ,PATH=str(venv)+os.pathsep+os.environ['PATH'])
first=snapshot();assert not first['compute'],'external compute workload exists'
assert first['host_memory']['MemAvailable_KiB']>=6*1024**2,'need 6 GiB available host RAM for startup'
cmd=['systemd-run','--user','--scope','--quiet','--unit',unit,'-p','MemoryMax=9G','-p','MemorySwapMax=0',str(venv/'python'),str(R/'capacity_matrix.py')]
begin=time.monotonic();child=subprocess.Popen(cmd,env=env,start_new_session=True)
try:
 with (R/'results/capacity-telemetry.jsonl').open('w') as log:
  while child.poll() is None:
   s=snapshot();s['allowed_root_pid']=child.pid;s['unit']=unit;s['elapsed_s']=time.monotonic()-begin
   for row in s['compute']:
    pid=int(row[0]);assert descendant(pid,child.pid),('external CUDA compute',pid)
    try:
     cg=next(x.split(':',2)[2] for x in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if x.startswith('0::'))
     d=Path('/sys/fs/cgroup')/cg.lstrip('/')
     s.setdefault('cgroups',{})[str(pid)]={k:(d/k).read_text().strip() for k in ['memory.current','memory.peak','memory.max','memory.swap.current','memory.swap.max','memory.events'] if (d/k).exists()}
    except OSError:pass
   log.write(json.dumps(s)+'\n');log.flush()
   assert s['host_memory']['MemAvailable_KiB']>=2*1024**2,'host available RAM below 2 GiB'
   fields=s['gpu'].split(', ')
   assert int(fields[8])-int(fields[7])>=128,'GPU free memory below 128 MiB'
   assert time.monotonic()-begin<5400,'matrix exceeded 90-minute bound'
   time.sleep(1)
 rc=child.returncode
 (R/'results/capacity-guard-status.json').write_text(json.dumps(dict(exit_code=rc,unit=unit,elapsed_s=time.monotonic()-begin,host_memory_max_gib=9,job_swap_max=0,host_available_reserve_gib=2,gpu_headroom_mib=128),indent=2))
 if rc:raise SystemExit(rc)
except BaseException:
 subprocess.run(['systemctl','--user','stop',unit+'.scope'],timeout=20,check=False)
 if child.poll() is None:
  os.killpg(child.pid,signal.SIGTERM)
  try:child.wait(timeout=5)
  except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
 raise
```

</details>

<details><summary>run_restart_guarded.py（原实测 SHA256 11853fc43936520835da292fde2d1b1fb21ec28d9e248f5556eb93f1cecbba76）</summary>

```python
import os,sys,json,time,subprocess,signal
from pathlib import Path
R=Path(__file__).resolve().parent
sys.path.insert(0,str(R.parent/'src/WarpInfer/benchmarks/audit'))
from guard import snapshot,descendant
unit='codex-qwen-restart-metrics-'+str(os.getpid())
venv=Path(os.environ["VENV_BIN"])
env=dict(os.environ,PATH=str(venv)+os.pathsep+os.environ['PATH'])
first=snapshot();assert not first['compute'],'external compute workload exists'
assert first['host_memory']['MemAvailable_KiB']>=6*1024**2,'need 6 GiB available host RAM for startup'
cmd=['systemd-run','--user','--scope','--quiet','--unit',unit,'-p','MemoryMax=9G','-p','MemorySwapMax=0',str(venv/'python'),str(R/'restart_matrix.py')]
begin=time.monotonic();child=subprocess.Popen(cmd,env=env,start_new_session=True)
try:
 with (R/'results/restart-telemetry.jsonl').open('w') as log:
  while child.poll() is None:
   s=snapshot();s['allowed_root_pid']=child.pid;s['unit']=unit;s['elapsed_s']=time.monotonic()-begin
   for row in s['compute']:
    pid=int(row[0]);assert descendant(pid,child.pid),('external CUDA compute',pid)
    try:
     cg=next(x.split(':',2)[2] for x in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if x.startswith('0::'))
     d=Path('/sys/fs/cgroup')/cg.lstrip('/')
     s.setdefault('cgroups',{})[str(pid)]={k:(d/k).read_text().strip() for k in ['memory.current','memory.peak','memory.max','memory.swap.current','memory.swap.max','memory.events'] if (d/k).exists()}
    except OSError:pass
   log.write(json.dumps(s)+'\n');log.flush()
   assert s['host_memory']['MemAvailable_KiB']>=2*1024**2,'host available RAM below 2 GiB'
   fields=s['gpu'].split(', ')
   assert int(fields[8])-int(fields[7])>=128,'GPU free memory below 128 MiB'
   assert time.monotonic()-begin<5400,'matrix exceeded 90-minute bound'
   time.sleep(1)
 rc=child.returncode
 (R/'results/restart-guard-status.json').write_text(json.dumps(dict(exit_code=rc,unit=unit,elapsed_s=time.monotonic()-begin,host_memory_max_gib=9,job_swap_max=0,host_available_reserve_gib=2,gpu_headroom_mib=128),indent=2))
 if rc:raise SystemExit(rc)
except BaseException:
 subprocess.run(['systemctl','--user','stop',unit+'.scope'],timeout=20,check=False)
 if child.poll() is None:
  os.killpg(child.pid,signal.SIGTERM)
  try:child.wait(timeout=5)
  except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
 raise
```

</details>

<details><summary>run_ablation_guarded.py（原实测 SHA256 3de77d5443867c41a466b53c5d9597102acb2d920117ecaba5c849d0e39828d0）</summary>

```python
import os,sys,json,time,subprocess,signal
from pathlib import Path
R=Path(__file__).resolve().parent
sys.path.insert(0,str(R.parent/'src/WarpInfer/benchmarks/audit'))
from guard import snapshot,descendant
unit='codex-qwen-ablation-metrics-'+str(os.getpid())
venv=Path(os.environ["VENV_BIN"])
env=dict(os.environ,PATH=str(venv)+os.pathsep+os.environ['PATH'])
first=snapshot();assert not first['compute'],'external compute workload exists'
assert first['host_memory']['MemAvailable_KiB']>=6*1024**2,'need 6 GiB available host RAM for startup'
cmd=['systemd-run','--user','--scope','--quiet','--unit',unit,'-p','MemoryMax=9G','-p','MemorySwapMax=0',str(venv/'python'),str(R/'ablation_matrix.py')]
begin=time.monotonic();child=subprocess.Popen(cmd,env=env,start_new_session=True)
try:
 with (R/'results/ablation-telemetry.jsonl').open('w') as log:
  while child.poll() is None:
   s=snapshot();s['allowed_root_pid']=child.pid;s['unit']=unit;s['elapsed_s']=time.monotonic()-begin
   for row in s['compute']:
    pid=int(row[0]);assert descendant(pid,child.pid),('external CUDA compute',pid)
    try:
     cg=next(x.split(':',2)[2] for x in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if x.startswith('0::'))
     d=Path('/sys/fs/cgroup')/cg.lstrip('/')
     s.setdefault('cgroups',{})[str(pid)]={k:(d/k).read_text().strip() for k in ['memory.current','memory.peak','memory.max','memory.swap.current','memory.swap.max','memory.events'] if (d/k).exists()}
    except OSError:pass
   log.write(json.dumps(s)+'\n');log.flush()
   assert s['host_memory']['MemAvailable_KiB']>=2*1024**2,'host available RAM below 2 GiB'
   fields=s['gpu'].split(', ')
   assert int(fields[8])-int(fields[7])>=128,'GPU free memory below 128 MiB'
   assert time.monotonic()-begin<5400,'matrix exceeded 90-minute bound'
   time.sleep(1)
 rc=child.returncode
 (R/'results/ablation-guard-status.json').write_text(json.dumps(dict(exit_code=rc,unit=unit,elapsed_s=time.monotonic()-begin,host_memory_max_gib=9,job_swap_max=0,host_available_reserve_gib=2,gpu_headroom_mib=128),indent=2))
 if rc:raise SystemExit(rc)
except BaseException:
 subprocess.run(['systemctl','--user','stop',unit+'.scope'],timeout=20,check=False)
 if child.poll() is None:
  os.killpg(child.pid,signal.SIGTERM)
  try:child.wait(timeout=5)
  except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
 raise
```

</details>

<details><summary>run_profile_guarded.py（原实测 SHA256 259655eb456d6067091f76c27d7064a08f4c4072093ca9da7c6b8c9df0463a65）</summary>

```python
import os,sys,json,time,subprocess,signal
from pathlib import Path
R=Path(__file__).resolve().parent
sys.path.insert(0,str(R.parent/'src/WarpInfer/benchmarks/audit'))
from guard import snapshot,descendant
mode=sys.argv[1];assert mode in ['legacy','batch']
unit='codex-qwen-profile-'+mode+'-'+str(os.getpid())
venv=Path(os.environ["VENV_BIN"])
env=dict(os.environ,PATH=str(venv)+os.pathsep+os.environ['PATH'])
first=snapshot();assert not first['compute'],'external compute workload exists'
assert first['host_memory']['MemAvailable_KiB']>=6*1024**2,'need 6 GiB available host RAM for startup'
cmd=['systemd-run','--user','--scope','--quiet','--unit',unit,'-p','MemoryMax=9G','-p','MemorySwapMax=0',str(venv/'python'),str(R/'qwen_profile.py'),mode]
begin=time.monotonic();child=subprocess.Popen(cmd,env=env,start_new_session=True)
try:
 with (R/('results/profile-'+mode+'-telemetry.jsonl')).open('w') as log:
  while child.poll() is None:
   s=snapshot();s['allowed_root_pid']=child.pid;s['unit']=unit;s['elapsed_s']=time.monotonic()-begin
   for row in s['compute']:
    pid=int(row[0]);assert descendant(pid,child.pid),('external CUDA compute',pid)
    try:
     cg=next(x.split(':',2)[2] for x in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if x.startswith('0::'))
     d=Path('/sys/fs/cgroup')/cg.lstrip('/')
     s.setdefault('cgroups',{})[str(pid)]={k:(d/k).read_text().strip() for k in ['memory.current','memory.peak','memory.max','memory.swap.current','memory.swap.max','memory.events'] if (d/k).exists()}
    except OSError:pass
   log.write(json.dumps(s)+'\n');log.flush()
   assert s['host_memory']['MemAvailable_KiB']>=2*1024**2,'host available RAM below 2 GiB'
   fields=s['gpu'].split(', ')
   assert int(fields[8])-int(fields[7])>=128,'GPU free memory below 128 MiB'
   assert time.monotonic()-begin<5400,'matrix exceeded 90-minute bound'
   time.sleep(1)
 rc=child.returncode
 (R/('results/profile-'+mode+'-guard-status.json')).write_text(json.dumps(dict(exit_code=rc,unit=unit,elapsed_s=time.monotonic()-begin,host_memory_max_gib=9,job_swap_max=0,host_available_reserve_gib=2,gpu_headroom_mib=128),indent=2))
 if rc:raise SystemExit(rc)
except BaseException:
 subprocess.run(['systemctl','--user','stop',unit+'.scope'],timeout=20,check=False)
 if child.poll() is None:
  os.killpg(child.pid,signal.SIGTERM)
  try:child.wait(timeout=5)
  except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
 raise
```

</details>

<details><summary>post_pipeline.py（原实测 SHA256 d8289f196ec48cf016d0333398873c921d6215cc123964ce028574993aee9068）</summary>

```python
import subprocess,sys,os,json,time,signal,hashlib
from pathlib import Path
R=Path(__file__).resolve().parent;ROOT=R.parent;OUT=R/'results';VENV=Path(os.environ["VENV_BIN"])
env=dict(os.environ,NV_BENCH_MAX_SWAP_MIB='2048',PATH=str(VENV)+os.pathsep+os.environ['PATH'])
manifest=[]
def run(name,cmd,extra=None,timeout=5400):
 print('START post',name,flush=True);begin=time.time();local=dict(env,**(extra or {}))
 with (R/'logs'/(name+'.stdout')).open('w') as stdout,(R/'logs'/(name+'.stderr')).open('w') as stderr:
  child=subprocess.Popen(list(map(str,cmd)),stdout=stdout,stderr=stderr,env=local,start_new_session=True)
  try:code=child.wait(timeout=timeout)
  except subprocess.TimeoutExpired:
   os.killpg(child.pid,signal.SIGTERM)
   try:child.wait(timeout=10)
   except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
   code=124
 manifest.append(dict(name=name,command=list(map(str,cmd)),exit_code=code,wall_s=time.time()-begin));(OUT/'post-manifest.json').write_text(json.dumps(manifest,indent=2));print('END post',name,'exit',code,flush=True)
 return code
def guarded(cmd):return [sys.executable,ROOT/'src/WarpInfer/benchmarks/audit/guard_command.py',OUT/'post-telemetry.jsonl','--',*cmd]
deadline=time.monotonic()+6000
while not (OUT/'qwen-guard-status.json').exists():
 assert time.monotonic()<deadline,'Qwen matrix did not finish within bounded wait'
 time.sleep(5)
status=json.loads((OUT/'qwen-guard-status.json').read_text());assert status['exit_code']==0,status
print('Main Qwen matrix completed; running remaining stages serially',flush=True)
run('warp-serving',guarded([R/'build/warp_requests',ROOT/'weights/stories15m/stories15M.bin',ROOT/'weights/stories15m/tokenizer.bin']))
run('warp-pretrained-260k',guarded([sys.executable,ROOT/'src/WarpInfer/benchmarks/round2/verify_pretrained.py',ROOT/'build/warp-cuda',R/'weights260k',OUT/'pretrained260k']))
run('tcp-serving',guarded([sys.executable,R/'tcp_matrix.py']),timeout=1800)
run('pack-kernels',guarded([R/'build/kvf_pack_kernel','vector']),dict(KVF_CUDA_RAW_CSV=str(OUT/'pack-kernel-samples.csv')))
for kernel in ['gather_kv_pages','scatter_kv_pages']:
 run('ncu-'+kernel,guarded(['ncu','--metrics','dram__throughput.avg.pct_of_peak_sustained_elapsed,dram__bytes_read.sum,dram__bytes_write.sum,sm__warps_active.avg.pct_of_peak_sustained_active,gpu__time_duration.sum','--clock-control','none','--cache-control','all','--kernel-name','regex:'+kernel,'--launch-count','1','--export',OUT/('ncu-'+kernel),R/'build/kvf_pack_kernel','vector']))
run('page-cache',[R/'build/page_cache_bench',OUT/'private-page-cache.bin',OUT/'page-cache-io-samples.csv'])
run('spdk-gpu-read',guarded([R/'build/spdk_gpu_read',ROOT/'hardware-followup/results/nvme-readonly/before-spdk.bin']))
run('spdk-region-after',[ROOT/'hardware-followup/build/nvme_readonly','snapshot','/etc/kvfabric/spdk-samsung.json','Samsungn1',1073741824,134217728,1048576,1,1,OUT/'after-spdk-gpu-read.bin'])
if (OUT/'after-spdk-gpu-read.bin').exists():
 a=hashlib.sha256((OUT/'after-spdk-gpu-read.bin').read_bytes()).hexdigest();b=hashlib.sha256((ROOT/'hardware-followup/results/nvme-readonly/before-spdk.bin').read_bytes()).hexdigest();assert a==b,'read-only region changed';(OUT/'spdk-region-integrity.json').write_text(json.dumps(dict(before_sha256=b,after_sha256=a,unchanged=True)))
run('uring-depth1-ablation',[sys.executable,R/'run_io_depth_guarded.py'])
run('capacity-matrix',[sys.executable,R/'run_capacity_guarded.py'])
run('restart-matrix',[sys.executable,R/'run_restart_guarded.py'])
run('legacy-capped-diagnostic',[sys.executable,R/'run_ablation_guarded.py'])
for mode in ['legacy','batch']:
 folder=OUT/('qwen-profile-'+mode);folder.mkdir(exist_ok=True);tmp=folder/'tmp';tmp.mkdir(exist_ok=True)
 run('nsys-qwen-'+mode,['nsys','profile','--trace=cuda,nvtx,osrt','--sample=none','--cpuctxsw=none','--trace-fork-before-exec=true','--capture-range=cudaProfilerApi','--capture-range-end=stop','--output',folder/'trace',sys.executable,R/'run_profile_guarded.py',mode],dict(NSYS_TMPDIR=str(tmp)))
 run('nsys-export-'+mode,['nsys','export','--type=sqlite','--output',folder/'trace.sqlite',folder/'trace.nsys-rep'])
print('FINISHED all post stages',flush=True)
```

</details>

<details><summary>analyze_results.py（原实测 SHA256 b0fde336c9665ac44d9f3f61a64ee74a1c751eca3d4290bebde36637d9d6c62f）</summary>

```python
from pathlib import Path
import json,csv,math,statistics,hashlib,collections
R=Path(__file__).resolve().parent;RES=R/'results';OUT=RES/'summary';OUT.mkdir(exist_ok=True)
def load(p):return json.loads(p.read_text())
def percentile(a,q):return sorted(map(float,a))[math.ceil(len(a)*q)-1] if a else None
def dist(a,k):return {k+f'_p{int(q*100)}':percentile([x[k] for x in a if x.get(k) is not None],q) for q in [.5,.95,.99]}
def save(name,a):
 if not a:return
 keys=list(dict.fromkeys(k for x in a for k in x))
 with (OUT/(name+'.csv')).open('w') as f:
  w=csv.DictWriter(f,fieldnames=keys,lineterminator='\n');w.writeheader();w.writerows(a)
SUMMARY={}
qwen=load(RES/'qwen-matrix/requests.json');cells=load(RES/'qwen-matrix/cells.json')
safe=[];event_cache={}
for x in qwen:
 if x['status']!='complete':continue
 folder=RES/'qwen-matrix'/f"r{x['round']}-{x['mode']}";event_path=folder/'kvfabric.jsonl'
 if folder not in event_cache:event_cache[folder]=[json.loads(line) for line in event_path.read_text().splitlines()] if event_path.exists() else []
 ev=[e for e in event_cache[folder] if e.get('request_id','').startswith(x['request_id']+'-')]
 y={k:x[k] for k in ['round','mode','case','index','input_tokens','shared_offered','output_tokens','concurrency','ttft_ms','ttlt_ms','ttot_ms','tpot_ms','prompt_sha256']}
 y['token_ids_verified']=x.get('token_ids_verified',False);y['output_sha256']=hashlib.sha256(json.dumps(x['output_ids'],separators=(',',':')).encode()).hexdigest()
 y['external_hit_tokens']=sum(e.get('tokens',0) for e in ev if e['event']=='hit');y['stored_tokens']=sum(e.get('tokens',0) for e in ev if e['event']=='stored')
 y['load_total_ms']=sum((e['end_ns']-e['begin_ns'])/1e6 for e in ev if e['event']=='load_total');y['load_h2d_scatter_sync_ms']=sum(e['h2d_scatter_sync_ms'] for e in ev if e['event']=='load_window');y['load_fetch_ms']=sum(e['fetch_ms'] for e in ev if e['event']=='load_window')
 y['multi_token_chunks']=sum(n>1 for n in x['output_chunk_sizes']);safe.append(y)
save('qwen-requests',safe)
groups=collections.defaultdict(list)
for x in qwen:groups[(x['mode'],x['case'])].append(x)
table=[]
for (mode,case),a in groups.items():
 good=[x for x in a if x['status']=='complete'];c=[x for x in cells if x['mode']==mode and x['case']==case];s=[x for x in safe if x['mode']==mode and x['case']==case]
 row=dict(mode=mode,case=case,input_tokens=good[0]['input_tokens'] if good else None,output_tokens=good[0]['output_tokens'] if good else None,concurrency=good[0]['concurrency'] if good else None,attempted=len(a),completed=len(good),failed=len(a)-len(good),verified=sum(x.get('token_ids_verified',False) for x in good),window_count=len(c),wall_s=sum(x['wall_s'] for x in c),qps=sum(x['completed'] for x in c)/sum(x['wall_s'] for x in c) if c else None,output_tokens_s=sum(x['completed']*x['output_tokens'] for x in c)/sum(x['wall_s'] for x in c) if c else None,load_failures=sum(x['load_failures'] for x in c),save_failures=sum(x['save_failures'] for x in c),save_skipped=sum(x['save_skipped'] for x in c),preemptions=sum(x['preemptions'] for x in c),actual_import_tokens=sum(x['external_hit_tokens'] for x in s),actual_stored_tokens=sum(x['stored_tokens'] for x in s),io_mode=next((x['io_mode'] for x in c if x['io_mode']),None))
 for k in ['ttft_ms','ttlt_ms','ttot_ms','tpot_ms']:row.update(dist(good,k))
 for q in [.5,.95,.99]:row[f'decode_tokens_s_p{int(q*100)}']=percentile([1000/x['tpot_ms'] for x in good if x.get('tpot_ms',0)>0],q)
 gaps=[v for x in good for v in x['itl_chunk_ms']];row.update({f'itl_chunk_ms_p{int(q*100)}':percentile(gaps,q) for q in [.5,.95,.99]})
 for k in ['load_total_ms','load_h2d_scatter_sync_ms','load_fetch_ms']:row.update(dist(s,k))
 table.append(row)
save('qwen-summary',table);save('qwen-windows',cells);SUMMARY['qwen']=table
for label in ['qwen-capacity','qwen-ablation-capped','qwen-uring-depth1']:
 p=RES/label/'requests.json'
 if not p.exists():continue
 a=load(p);a=list(a.values()) if isinstance(a,dict) else a;safe=[]
 for x in a:
  if x.get('status')!='complete':continue
  y={k:x.get(k) for k in ['mode','index','prefix_group','prompt_tokens','output_tokens','ttft_ms','ttlt_ms','ttot_ms','tpot_ms','token_ids_verified','external_hit_tokens_events','stored_tokens_events','prompt_sha256']};y['output_sha256']=hashlib.sha256(json.dumps(x['output_ids'],separators=(',',':')).encode()).hexdigest()
  folder=RES/label/x['mode'] if label=='qwen-capacity' else RES/label;ep=folder/'kvfabric.jsonl'
  if ep not in event_cache:event_cache[ep]=[json.loads(z) for z in ep.read_text().splitlines()] if ep.exists() else []
  ev=[e for e in event_cache[ep] if e.get('request_id','').startswith(x['request_id']+'-')]
  y['load_total_ms']=sum((e['end_ns']-e['begin_ns'])/1e6 for e in ev if e['event']=='load_total');y['load_h2d_scatter_sync_ms']=sum(e['h2d_scatter_sync_ms'] for e in ev if e['event']=='load_window');y['load_fetch_ms']=sum(e['fetch_ms'] for e in ev if e['event']=='load_window');safe.append(y)
 save(label+'-requests',safe)
 group=collections.defaultdict(list)
 for x in a:group[x.get('mode','cpu_legacy_capped_diagnostic')].append(x)
 t=[];cell=load(RES/label/'cells.json') if (RES/label/'cells.json').exists() else [load(RES/label/'cell.json')]
 for mode,g in group.items():
  good=[x for x in g if x.get('status')=='complete'];c=next((x for x in cell if x.get('mode',mode)==mode),{})
  z=dict(mode=mode,attempted=len(g),completed=len(good),verified=sum(x.get('token_ids_verified',False) for x in good),qps=c.get('qps'),output_tokens_s=c.get('output_tokens_s'),load_failures=c.get('load_failures'),save_failures=c.get('save_failures'),io_mode=c.get('io_mode'),token_sources=json.dumps(c.get('token_sources',{}),sort_keys=True))
  for k in ['ttft_ms','ttlt_ms','ttot_ms','tpot_ms']:z.update(dist(good,k))
  for k in ['load_total_ms','load_h2d_scatter_sync_ms','load_fetch_ms']:z.update(dist([x for x in safe if x['mode']==mode],k))
  t.append(z)
 save(label+'-summary',t);SUMMARY[label]=t
if (RES/'qwen-restart/results.json').exists():
 a=load(RES/'qwen-restart/results.json');t=[];safe=[]
 for role,z in a.items():
  if role=='producer':continue
  good=z['requests'];x=dict(role=role,n=len(good),qps=z['qps'],output_tokens_s=z['output_tokens_s'],load_failures=z['load_failures'],service_survived_worker_exit=z['service_survived_worker_exit'],verified=sum(x['token_ids_verified'] for x in good),worker_startup_to_ready_s=z.get('worker_startup_to_ready_s'),first_after_restart_ttft_ms=(z.get('first_after_restart') or {}).get('ttft_ms'),worker_start_to_first_token_s=z.get('worker_start_to_first_token_s'))
  for k in ['ttft_ms','ttot_ms','tpot_ms']:x.update(dist(good,k))
  t.append(x)
  for v in good:safe.append({k:v.get(k) for k in ['role','index','prompt_tokens','output_tokens','ttft_ms','ttlt_ms','ttot_ms','tpot_ms','token_ids_verified','external_hit_tokens_events','prompt_sha256']})
 save('qwen-restart-summary',t);save('qwen-restart-requests',safe);SUMMARY['restart']=t
if (R/'logs/warp-serving.stdout').exists():
 with (R/'logs/warp-serving.stdout').open() as f:warp=list(csv.DictReader(f))
 if warp:
  groups=collections.defaultdict(list);safe=[];identity=collections.defaultdict(set)
  for x in warp:
   key=(x['input_tokens'],x['request']);identity[key].add(x['output_ids'])
   y={k:v for k,v in x.items() if k not in ['output_ids','itl_ns']};y['output_sha256']=hashlib.sha256(x['output_ids'].encode()).hexdigest();safe.append(y);groups[(x['input_tokens'],x['concurrency'],x['mode'])].append(x)
  save('warp-requests',safe);t=[];windows=[]
  for (length,c,mode),a in groups.items():
   batches={x['round']:x for x in a};wall=sum(int(x['batch_wall_ns']) for x in batches.values())/1e9
   z=dict(input_tokens=length,concurrency=c,mode=mode,requests=len(a),batches=len(batches),qps=len(a)/wall,output_tokens_s=32*len(a)/wall,token_ids_all_modes_rounds_match=all(len(identity[(length,x['request'])])==1 for x in a))
   for source,name in [('ttft_ns','ttft_ms'),('ttlt_ns','ttlt_ms'),('ttot_ns','ttot_ms')]:
    for q in [.5,.95,.99]:z[name+f'_p{int(q*100)}']=percentile([int(x[source])/1e6 for x in a],q)
   for q in [.5,.95,.99]:z[f'tpot_ms_p{int(q*100)}']=percentile([(int(x['ttlt_ns'])-int(x['ttft_ns']))/31e6 for x in a],q)
   gaps=[int(g)/1e6 for x in a for g in x['itl_ns'].split()]
   for q in [.5,.95,.99]:z[f'itl_ms_p{int(q*100)}']=percentile(gaps,q)
   t.append(z);windows.extend({k:v for k,v in x.items() if k in ['input_tokens','concurrency','round','mode','batch_wall_ns','batch_qps','batch_output_tokens_s']} for x in batches.values())
  save('warp-summary',t);save('warp-windows',windows);SUMMARY['warp']=t
if (RES/'tcp-matrix/requests.json').exists():
 a=load(RES/'tcp-matrix/requests.json');cells=load(RES/'tcp-matrix/cells.json');groups=collections.defaultdict(list);safe=[]
 for x in a:
  groups[(x['device'],x['backend'],x['concurrency'])].append(x)
  safe.append({k:v for k,v in x.items() if k not in ['output_hex','itl_ms','start_ns','first_ns','last_ns','end_ns']})
 save('tcp-requests',safe);t=[]
 for (device,backend,c),a in groups.items():
  good=[x for x in a if x['status']=='complete'];w=[x for x in cells if x['device']==device and x['backend']==backend and x['concurrency']==c]
  z=dict(device=device,backend=backend,concurrency=c,attempted=len(a),completed=len(good),failed=len(a)-len(good),text_verified=sum(x.get('output_text_verified',False) for x in good),qps=sum(x['completed'] for x in w)/sum(x['wall_s'] for x in w),output_tokens_s=32*sum(x['completed'] for x in w)/sum(x['wall_s'] for x in w))
  for k in ['ttft_ms','ttlt_ms','ttot_ms','tpot_ms']:z.update(dist(good,k))
  gaps=[v for x in good for v in x['itl_ms']];z.update({f'itl_ms_p{int(q*100)}':percentile(gaps,q) for q in [.5,.95,.99]});t.append(z)
 save('tcp-summary',t);save('tcp-windows',cells);SUMMARY['tcp']=t
(OUT/'all-summary.json').write_text(json.dumps(SUMMARY,indent=2))
print({k:len(v) for k,v in SUMMARY.items()})
```

</details>

<details><summary>analyze_storage.py（原实测 SHA256 a7674cd94fa15b35ad41586d2ebe146896f0be1edd00d292afca476a85bad31e）</summary>

```python
from pathlib import Path
import csv,json,math,collections
R=Path(__file__).resolve().parent;RES=R/'results';OUT=RES/'summary';OUT.mkdir(exist_ok=True)
def read(p,header=None):
 if not p.exists():return []
 lines=p.read_text().splitlines()
 if header:lines=lines[next(i for i,x in enumerate(lines) if x.startswith(header)):]
 return list(csv.DictReader(lines))
def pct(a,q):return sorted(map(float,a))[math.ceil(len(a)*q)-1]
def save(name,rows):
 if not rows:return
 with (OUT/(name+'.csv')).open('w') as f:
  w=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n');w.writeheader();w.writerows(rows)
summary={}
windows=read(R/'logs/page-cache.stdout','round,position,mode,');ios=read(RES/'page-cache-io-samples.csv')
if windows:
 groups=collections.defaultdict(list)
 for x in windows:groups[x['mode']].append(x)
 table=[]
 for mode,a in groups.items():
  lat=[float(x['latency_ns'])/1e3 for x in ios if x['mode']==mode]
  z=dict(mode=mode,windows=len(a),ios=len(lat),block_bytes=1048576,qd=1,payload_bytes_per_window=167772160,throughput_MiB_s=160*len(a)*1e9/sum(float(x['wall_ns']) for x in a),cpu_cores=sum(float(x['cpu_ns']) for x in a)/sum(float(x['wall_ns']) for x in a),before_cache_bytes_max=max(int(x['before_cache_bytes']) for x in a),after_cache_bytes_min=min(int(x['after_cache_bytes']) for x in a),after_cache_bytes_max=max(int(x['after_cache_bytes']) for x in a),verified_windows=sum(int(x['verified_bytes'])==167772160 for x in a))
  for q in [.5,.95,.99]:z[f'io_us_p{int(100*q)}']=pct(lat,q);z[f'window_ms_p{int(100*q)}']=pct([float(x['wall_ns'])/1e6 for x in a],q)
  table.append(z)
 save('page-cache-windows',windows);save('page-cache-summary',table);summary['page_cache']=table
samples=read(R/'logs/spdk-gpu-read.stdout','round,payload_bytes,')
if samples:
 z=dict(samples=len(samples),payload_bytes=16777216,block_bytes=524288,qd=32,verified_samples=sum(int(x['verified_bytes'])==16777216 for x in samples),direct_registered_spdk_dma_all=all(int(x['direct_registered_spdk_dma']) for x in samples),fallback_pinned_staging_any=any(int(x['fallback_pinned_staging']) for x in samples),mean_cpu_cores=sum(float(x['process_cpu_ns']) for x in samples)/sum(float(x['wall_ns']) for x in samples),throughput_MiB_s=16*len(samples)*1e9/sum(float(x['wall_ns']) for x in samples))
 for k in ['wall_ns','process_cpu_ns','crc_ns','cpu_staging_ns']:
  for q in [.5,.95,.99]:z[k.replace('_ns','_ms')+f'_p{int(100*q)}']=pct([float(x[k])/1e6 for x in samples],q)
 save('spdk-gpu-read-samples',samples);save('spdk-gpu-read-summary',[z]);summary['spdk_gpu']=[z]
pack=read(RES/'pack-kernel-samples.csv')
if pack:
 table=[]
 for mode in ['scatter','gather']:
  a=[x for x in pack if x['direction']==mode];z=dict(direction=mode,samples=len(a),payload_bytes=75497472,host_device_payload_copies_in_timed_range=0)
  for q in [.5,.95,.99]:z[f'kernel_ms_p{int(100*q)}']=pct([x['elapsed_ms'] for x in a],q)
  z['logical_GiB_s_at_p50']=75497472/(z['kernel_ms_p50']/1000)/(1<<30);table.append(z)
 save('pack-kernel-summary',table);summary['pack_kernel']=table
(OUT/'storage-summary.json').write_text(json.dumps(summary,indent=2));print(summary)
```

</details>

<details><summary>analyze_profiles.py（原实测 SHA256 930efc9c6ec930cc441e9e75877d6be78e267940bca86ad5e332d06e78d6dfb2）</summary>

```python
import sqlite3,json,csv,subprocess,collections,bisect
from pathlib import Path
R=Path(__file__).resolve().parent;OUT=R/'results/summary';OUT.mkdir(exist_ok=True)
rows=[]
for mode in ['legacy','batch']:
 p=R/'results'/('qwen-profile-'+mode)/'trace.sqlite'
 if not p.exists():continue
 c=sqlite3.connect('file:'+str(p)+'?mode=ro',uri=True)
 names=['kvfabric.load.total','kvfabric.h2d','kvfabric.scatter','kvfabric.sync.load']
 ranges=c.execute('''SELECT n.start,n.end,n.globalTid,coalesce(n.text,s.value) FROM NVTX_EVENTS n LEFT JOIN StringIds s ON s.id=n.textId WHERE n.end IS NOT NULL AND coalesce(n.text,s.value) IN (?,?,?,?)''',names).fetchall()
 outer=sorted([x for x in ranges if x[3]=='kvfabric.load.total'])
 copies=c.execute('''SELECT r.start,r.end,r.globalTid,m.bytes,m.copyKind FROM CUPTI_ACTIVITY_KIND_RUNTIME r JOIN StringIds s ON s.id=r.nameId JOIN CUPTI_ACTIVITY_KIND_MEMCPY m ON m.correlationId=r.correlationId AND m.globalPid=(r.globalTid & -16777216) WHERE s.value LIKE 'cudaMemcpy%' ''').fetchall()
 bytid=collections.defaultdict(list)
 for x in copies:bytid[x[2]].append(x)
 for a in bytid.values():a.sort()
 starts={tid:[x[0] for x in a] for tid,a in bytid.items()}
 for index,o in enumerate(outer):
  nested=[x for x in ranges if x[2]==o[2] and x[0]>=o[0] and x[1]<=o[1]]
  selected=[]
  for n in nested:
   if n[3]!='kvfabric.h2d':continue
   a=bytid[n[2]];lo=bisect.bisect_left(starts[n[2]],n[0]);hi=bisect.bisect_left(starts[n[2]],n[1]);selected.extend(x for x in a[lo:hi] if x[4]==1 and x[3]>=4096)
  counts=collections.Counter(x[3] for x in selected)
  row=dict(mode=mode,load=index+1,payload_h2d_copy_count=len(selected),payload_h2d_bytes=sum(x[3] for x in selected),copy_sizes=json.dumps(dict(counts),sort_keys=True),load_total_host_ms=(o[1]-o[0])/1e6)
  for name in names[1:]:row[name.replace('kvfabric.','').replace('.','_')+'_host_ms']=sum(x[1]-x[0] for x in nested if x[3]==name)/1e6
  row['h2d_scatter_sync_host_ms']=sum(row[k] for k in ['h2d_host_ms','scatter_host_ms','sync_load_host_ms'])
  rows.append(row)
 c.close()
if rows:
 with (OUT/'nsys-copy-counts.csv').open('w') as f:
  w=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n');w.writeheader();w.writerows(rows)
 (OUT/'nsys-copy-counts.json').write_text(json.dumps(rows,indent=2));print(rows)
ncu=[]
for p in (R/'results').glob('ncu-*.ncu-rep*'):
 x=subprocess.run(['ncu','--import',str(p),'--csv','--page','raw'],text=True,capture_output=True,check=True)
 p.with_suffix('.raw.csv').write_text(x.stdout)
 a=list(csv.reader(x.stdout.splitlines()));i=next(j for j,row in enumerate(a) if 'Kernel Name' in row);headers=a[i];units=a[i+1]
 metrics=['dram__throughput.avg.pct_of_peak_sustained_elapsed','dram__bytes_read.sum','dram__bytes_write.sum','sm__warps_active.avg.pct_of_peak_sustained_active','gpu__time_duration.sum']
 for row in a[i+2:]:
  if len(row)!=len(headers):continue
  d=dict(zip(headers,row));r=dict(case=p.stem,kernel=d['Kernel Name'])
  for m in metrics:r[m]=d[m];r[m+'_unit']=units[headers.index(m)]
  ncu.append(r)
if ncu:
 with (OUT/'ncu-pack.csv').open('w') as f:
  w=csv.DictWriter(f,fieldnames=list(ncu[0]),lineterminator='\n');w.writeheader();w.writerows(ncu)
print('Profiler summary rows:',len(rows),len(ncu))
```

</details>

<details><summary>validate_evidence.py（原实测 SHA256 e19be4b8584067645c405f7fad6ef2c6b28e45d6db75483cca64788315583f6f）</summary>

```python
from pathlib import Path
import json,csv,sys,collections
R=Path(__file__).resolve().parent;RES=R/'results';S=RES/'summary';checks={}
def load(p):return json.loads(p.read_text())
def rows(p):return list(csv.DictReader(p.open()))
q=load(RES/'qwen-matrix/requests.json');c=load(RES/'qwen-matrix/cells.json');v=load(RES/'qwen-matrix/correctness.json')
assert len(q)==510 and len(c)==34 and v['verified']==510 and not v['mismatches'] and not v['unverified'],v
assert all(x['status']=='complete' and x['token_ids_verified'] for x in q)
assert all(x['external_hit_tokens_events']==(0 if x['mode']=='recompute' else x['shared_offered']) for x in q)
assert all(not x['failed'] and not x['load_failures'] and not x['save_failures'] and not x['preemptions'] and not x['multi_token_chunks'] for x in c)
assert all(x['token_sources']['external_kv_transfer']==(0 if x['mode']=='recompute' else 15*x['shared_offered']) and x['token_sources']['local_cache_hit']==0 for x in c)
checks['qwen_main']=dict(requests=510,windows=34,verified=510,load_failure=0,save_failure=0,save_skipped_staging_busy=sum(x['save_skipped'] for x in c),preemptions=0,actual_skipped_prefill_verified=True)
if '--main-only' in sys.argv:
 (RES/'main-evidence-validation.json').write_text(json.dumps(checks,indent=2));print(checks);sys.exit(0)
manifest=load(RES/'post-manifest.json');assert len(manifest)==17,(len(manifest),[(x['name'],x['exit_code']) for x in manifest]);assert all(x['exit_code']==0 for x in manifest),manifest
w=rows(S/'warp-requests.csv');ws=rows(S/'warp-summary.csv');assert len(w)==2340 and len(ws)==18 and all(x['token_ids_all_modes_rounds_match']=='True' for x in ws)
assert all(int(x['preemptions'])==0 and int(x['reused'])==0 and (int(x['flash_prefill_tokens'])>0)==(x['mode']=='f16_graph_flash') and int(x['forward_tokens'])==int(x['concurrency'])*(int(x['input_tokens'])+31) and int(x['ttft_ns'])<=int(x['ttlt_ns'])<=int(x['ttot_ns']) for x in w)
checks['warp']=dict(requests=2340,windows=540,token_ids_match_all_modes_rounds_concurrency=True,flash_executed=True)
t=load(RES/'tcp-matrix/requests.json');assert len(t)==540 and all(x['status']=='complete' and x['output_text_verified'] and x['emitted_token_frames']==32 for x in t)
checks['tcp']=dict(requests=540,verified_stream_text=540,protocol_exposes_token_ids=False)
for label,n in [('qwen-capacity',120),('qwen-ablation-capped',30),('qwen-uring-depth1',30)]:
 a=load(RES/label/'requests.json');assert len(a)==n and all(x['status']=='complete' and x['token_ids_verified'] for x in a),(label,len(a));checks[label]=dict(requests=n,verified=n)
restart=load(RES/'qwen-restart/validation.json');assert restart['verified_requests']==30 and restart['shared_service_boot_unchanged'] and restart['no_consumer_writes'];checks['restart']=restart
ns=rows(S/'nsys-copy-counts.csv');assert len(ns)==6
for x in ns:assert int(x['payload_h2d_bytes'])==301989888 and int(x['payload_h2d_copy_count'])==(18432 if x['mode']=='legacy' else 4),x
checks['nsys']=dict(loads=6,bytes_per_load=301989888,legacy_copy_count=18432,batch_copy_count=4)
st=load(S/'storage-summary.json');assert all(x['windows']==30 and x['ios']==4800 and x['verified_windows']==30 and x['before_cache_bytes_max']==0 for x in st['page_cache']);assert st['spdk_gpu'][0]['verified_samples']==30 and st['spdk_gpu'][0]['samples']==30
assert load(RES/'spdk-region-integrity.json')['unchanged'];checks['storage']=dict(page_cache_windows=90,io_samples=14400,spdk_gpu_verified=30,raw_region_unchanged=True)
(RES/'evidence-validation.json').write_text(json.dumps(checks,indent=2));print(json.dumps(checks,indent=2))
```

</details>
