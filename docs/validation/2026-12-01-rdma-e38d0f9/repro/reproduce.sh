#!/bin/bash
set -euo pipefail
task_root=${1:?new absolute working directory required}
task_model=${2:?absolute Qwen2.5-3B-Instruct directory required}
case "$task_root" in /*) ;; *) exit 2;; esac
test ! -e "$task_root"
task_scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "$task_root/"{logs,raw,repro,environment}
cp -- "$task_scripts"/*.py "$task_scripts"/*.c "$task_scripts"/setup-rxe-portable.sh "$task_root/repro/"
git clone https://github.com/sahal-colder/kv-fabric.git "$task_root/source" > "$task_root/logs/clone.log" 2>&1
cd -- "$task_root/source"
git checkout --detach e38d0f96fde24875066dc17f8cad26b1a3b9ad5e >> ../logs/clone.log 2>&1
cmake -S . -B ../build -DCMAKE_BUILD_TYPE=Release -DMINIINFER_WITH_URING=ON -DMINIINFER_WITH_SPDK=ON -DINFER_SPDK_ROOT=/opt/spdk -DMINIINFER_WITH_CUDA=ON -DNANO_WITH_CUDA=ON -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89 > ../logs/configure.log 2>&1
cmake --build ../build -j4 > ../logs/build.log 2>&1
run() { python3 ../repro/run_logged.py "$@"; }
pkexec /bin/bash ../repro/setup-rxe-portable.sh "$task_root" &
task_setup_pid=$!
cleanup() { touch ../raw/stop-monitor ../raw/request-cleanup; wait "$task_setup_pid" || true; }
trap cleanup EXIT
for task_tick in $(seq 1 120); do
  test ! -f ../raw/rxe-ready.txt || break
  kill -0 "$task_setup_pid"
  sleep 1
done
test -f ../raw/rxe-ready.txt
run rping -- python3 ../repro/rping_probe.py
run nano-rdma-cpu -- python3 tests/nanovllm/test_shared_inference.py --service ../build/bin/kvf-cache-service --worker ../build/bin/test_nano_remote_worker --device cpu --transport rdma --listen 192.0.2.201:0
run nano-original-rdma-cuda -- python3 tests/nanovllm/test_shared_inference.py --service ../build/bin/kvf-cache-service --worker ../build/bin/test_nano_remote_worker --device cuda --transport rdma --listen 192.0.2.201:0
run nano-evidence-rdma-cpu -- python3 ../repro/nano_rdma_evidence.py --device cpu
run nano-evidence-rdma-cuda -- python3 ../repro/nano_rdma_evidence.py --device cuda
run miniinfer-cross-rdma -- python3 ../repro/miniinfer_rdma_cross.py
run transport-proof -- python3 ../repro/transport_probe.py
run ctest -- ctest --test-dir ../build --output-on-failure --output-junit ../raw/ctest.xml -j1
run pytest-audit -- python3 -m pytest -v -ra tests/vllm/test_audit.py --junitxml=../raw/pytest-audit.xml
cc -shared -fPIC -O2 -Wall -Wextra ../repro/rsocket_audit.c -Wl,--no-as-needed -lrdmacm -ldl -pthread -o ../librsocket-audit.so > ../logs/audit-build.log 2>&1
mkdir -p ../raw/rsocket-audit
run audit-nano-rdma -- env LD_PRELOAD="$task_root/librsocket-audit.so" KVF_RDMA_AUDIT_DIR="$task_root/raw/rsocket-audit" python3 tests/nanovllm/test_shared_inference.py --service ../build/bin/kvf-cache-service --worker ../build/bin/test_nano_remote_worker --device cpu --transport rdma --listen 192.0.2.201:0
run prepare-model -- /usr/bin/python3 scripts/test_shared_kv_concurrent.py --prepare-model ../raw/tiny-llama
run concurrent-rdma-vllm -- /usr/bin/python3 ../repro/run_concurrent.py
run vllm-rdma-faults -- /usr/bin/python3 ../repro/vllm_rdma_faults.py
run benchmark-rdma-uring -- /usr/bin/python3 ../repro/bench_rdma_three_paths.py --model "$task_model" --backend uring --network rdma --tag benchmark-rdma-uring
run benchmark-tcp-spdk -- /usr/bin/python3 ../repro/bench_rdma_three_paths.py --model "$task_model" --backend spdk --network tcp --tag benchmark-tcp-spdk
run benchmark-rdma-spdk -- /usr/bin/python3 ../repro/bench_rdma_three_paths.py --model "$task_model" --backend spdk --network rdma --tag benchmark-rdma-spdk
run benchmark-tcp-uring -- /usr/bin/python3 ../repro/bench_rdma_three_paths.py --model "$task_model" --backend uring --network tcp --tag benchmark-tcp-uring
run extract-nano -- python3 ../repro/extract_nano.py
run summarize -- python3 ../repro/summarize.py
