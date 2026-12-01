"""Exercise shared prefix reuse across real Nano-VLLM processes."""

import argparse
import os
from pathlib import Path
import tempfile

from test_remote_inference import Child, NoCuda, OTHER, PAGE, SOURCE, TARGET, fixtures, match


def service(binary, work, env, listen="127.0.0.1:0", transport="tcp"):
    return Child([binary, "--backend", "uring", "--target", work / "cache.bin",
                  "--listen", listen, "--transport", transport, "--page-bytes", "4096",
                  "--capacity", "1048576", "--depth", "8"], directory=True, env=env)


def run(args, work):
    files = fixtures(work)
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
               NV_TEST_KV_TRANSPORT=args.transport)

    def worker(mode, endpoint="-", tenant="test"):
        return Child([args.worker, *files, args.device, mode, endpoint, tenant, PAGE, 48, 2000, 8], env=env)

    with worker("cold") as baseline:
        cold = baseline.infer(TARGET, command="inspect")
        other_cold = baseline.infer(OTHER)
    with service(args.service, work, env, args.listen, args.transport) as cache:
        endpoint = cache.endpoint.split()[0]
        with worker("remote", endpoint) as publisher:
            published = publisher.infer(SOURCE, command="inspect")
            assert published["remote_published_pages"] == 5, published
        with worker("remote", endpoint) as consumer:
            result = consumer.infer(TARGET, command="inspect")
            match(result, cold, skip=20)
            assert result["active_transport"] == ("TCP" if args.transport == "tcp" else "RDMA_RSOCKET")
            assert result["remote_hit_pages"] == 5 and result["data_requests"] == 1, result
            assert result["kv_page_hashes"] == cold["kv_page_hashes"], result
            assert result["kv_page_hashes"][:5] == published["kv_page_hashes"], published
        with worker("remote", endpoint) as consumer:
            match(consumer.infer(OTHER), other_cold, skip=0)
        with worker("remote", endpoint, tenant="different") as consumer:
            match(consumer.infer(TARGET), cold, skip=0)
    with worker("remote", endpoint) as consumer:
        result = consumer.infer(TARGET, command="inspect")
        match(result, cold, skip=0)
        assert result["remote_prefetch_failures"] == 1, result
        assert result["kv_page_hashes"] == cold["kv_page_hashes"], result
    print(f"shared cache: {args.device}/{args.transport}, 5 exact pages after publisher exit, misses and fallback passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--service", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--listen", default="127.0.0.1:0")
    parser.add_argument("--transport", choices=("tcp", "rdma"), default="tcp")
    options = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory(prefix="nano-shared-") as tmp:
            run(options, Path(tmp))
    except NoCuda:
        raise SystemExit(77) from None
