# KV-Fabric CUDA load audit

Keep builds, weights, raw JSON/logs and cache files outside the source checkout.
The helpers require the same Python environment as vLLM 0.31.0, BF16 Qwen2.5-3B,
PyTorch, nvtx, NumPy and the CUDA-enabled KV-Fabric bridge. `vllm` must be on PATH.
Use one GPU workload at a time and reserve host RAM before starting.

```bash
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export VLLM_BATCH_INVARIANT=1 OMP_NUM_THREADS=2
python3 scripts/audit/bench_pipeline_load.py --build "$BUILD" --out "$RESULTS/cpu-load" --tier cpu
python3 scripts/audit/bench_pipeline_load.py --build "$BUILD" --out "$RESULTS/disk-load" --tier disk --depths 4 8 16
python3 scripts/audit/bench_pipeline_serving.py --build "$BUILD" --model "$MODEL" --out "$RESULTS/cpu-apc"
python3 scripts/audit/bench_pipeline_serving.py --build "$BUILD" --model "$MODEL" --out "$RESULTS/disk-serving" --suite disk --baseline-repo "$BASELINE_REPO"
```

The load helper alternates serial/pipeline order for five warm-up pairs and 30
measured pairs per tier/depth. It loads 512 Qwen-shaped pages (288 MiB) into
shuffled GPU block IDs and checks every byte outside the timed load. Data is
reused without explicit L2 eviction; disk uses private files with O_DIRECT and
requires `direct-uring-fixed`. Depth groups are sequential, so do not treat the
cross-depth comparison as a randomized device trial. CPU time counts threads in
the loader process and excludes the separate directory process.

The serving helper regenerates two deterministic 8K prefixes and 30 alternating
16K-input/16-output prompts. It first computes reference output token IDs with
prefix caching disabled, unless `--reference` supplies a prior compatible
recompute `requests.json`. All prompts must have a matching reference hash.
Each fresh server primes both prefixes, warms four full requests, and measures
15 requests. Round two reverses mode order and uses the remaining 15 prompts.
CUDA graphs are disabled, GPU KV budget is 768 MiB, host cache about 1.5 GiB,
scheduler budget 2048 tokens, and concurrency one. The CPU suite enables GPU APC
for serial KV-Fabric, pipelined KV-Fabric and vLLM native CPU offload. The disk
suite isolates external loads with APC disabled and compares original depth 4
with candidate pipeline/depth 16. Each request must match all 16 reference IDs.
Failures are retained before raising an assertion. Input is synthetic token IDs,
not an answer-quality evaluation.

TTFT starts immediately before the HTTP request and ends at the first returned
token; TTOT ends after the stream is fully consumed. JSON assembly/tokenization
are outside the interval. TPOT spans first to last token divided by 15. QPS uses
completed requests divided by the sequential request window, excluding startup,
prefix priming and warm-up. Native offload has no KV-Fabric load instrumentation;
its missing `load_total_ms` is not a zero-latency load. Raw files include IDs and
per-request timings; only aggregate and sanitized sample CSV belong in reports.

```bash
python3 -m pytest -q tests/vllm/test_audit.py
python3 tests/vllm/test_connector_roundtrip.py --model "$MODEL" --library "$BUILD/src/integration/libkvf_vllm.so" --directory "$BUILD/bin/kvfabricd" --out "$RESULTS/roundtrip" --cuda-load-pipeline --require-uring-fixed
python3 tests/vllm/test_pipeline_remote.py "$BUILD" "$RESULTS/remote-pipeline"
```

The last test creates two actual bridge Workers and uses TCP to exercise owned
misses followed by regular or direct receives from CPU/disk sources into four
CUDA chunks. It checks all GPU bytes, uses no RDMA device, and makes no physical
RDMA or GPUDirect performance claim. All disk writes are confined to new private
files in the requested results directory.

The timeout roundtrip uses a test-only connector subclass to set a 1 ms load deadline after opening the Worker. Publication retains its normal RPC timeout so the seed cache is established before the intended receive failure.
