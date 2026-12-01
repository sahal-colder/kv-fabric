# KV-Fabric for vLLM V1

KV-Fabric connects vLLM 0.31.0 on Linux to a resident `kvf-cache-service`. The
connector supports CUDA, BF16 NHD, TP=PP=1, one causal full-attention group
and complete 16-token KV blocks. Workers sharing an immutable checkpoint,
tokenizer, layout and tenant can reuse prefixes across Worker restarts.

## Build and configure

```sh
cmake -S . -B build-vllm -DCMAKE_BUILD_TYPE=Release \
  -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON \
  -DMINIINFER_WITH_URING=ON
cmake --build build-vllm -j
ctest --test-dir build-vllm --output-on-failure
```

Start the [shared cache service](../../docs/SHARED-KV-SERVICE.md) with io_uring
or SPDK. Use the [connector config](../../config/shared-kv-vllm.example.json)
with the path to `libkvf_vllm.so`, the service endpoint and an immutable
`checkpoint_id`. Set `shared_store.network` to `rdma` when the service
listens on an RDMA endpoint. The default is `tcp`.

The native GPU prefix cache can run alongside the connector. External loads
stage complete batches in pinned host buffers, then copy them into GPU KV
blocks. vLLM receives a completion after the entire load drains. Failed
loads use the configured `recompute` policy. The connector skips requests
with cache salts, adapters or multimodal features.

- `save_prefix_tokens` limits writeback to complete pages within a prefix budget.
- `disable_save` allows a read-only consumer.
- `cuda_batch` enables CUDA gather and scatter. `cuda_load_pipeline` enables
  a second staging slot so a cache read can overlap the previous GPU upload.
  It defaults to off because the second slot uses additional pinned and device memory.

Use [the two-worker fixture](../../scripts/test_shared_kv_concurrent.py) to
check that an independent consumer can load exact KV pages after the
publisher exits. [Recorded performance](../../docs/performance/ubuntu-native-2026-11-30-serving-metrics.md)
includes the tested workload and comparisons at that revision.
