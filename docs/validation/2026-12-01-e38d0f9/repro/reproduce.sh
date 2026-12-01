#!/usr/bin/env bash
set -euo pipefail
# Usage: bash reproduce.sh /absolute/new-validation-root /absolute/Qwen2.5-3B-Instruct
task_root=${1:?new absolute working directory required}
task_model=${2:?absolute model directory required}
case "$task_root" in /*) ;; *) exit 2;; esac
test ! -e "$task_root"
task_scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "$task_root/output/logs" "$task_root/output/raw" "$task_root/output/repro" "$task_root/output/environment"
cp -- "$task_scripts"/*.py "$task_root/output/repro/"
git clone https://github.com/sahal-colder/kv-fabric.git "$task_root/source" > "$task_root/output/logs/clone.log" 2>&1
cd -- "$task_root/source"
git checkout --detach e38d0f96fde24875066dc17f8cad26b1a3b9ad5e >> ../output/logs/clone.log 2>&1
run() { python3 ../output/repro/run_logged.py "$@"; }
run configure-default -- cmake -S . -B ../build-default -DCMAKE_BUILD_TYPE=Release
run build-default -- cmake --build ../build-default -j 6
run ctest-default -- ctest --test-dir ../build-default --output-on-failure --output-junit ../output/raw/ctest-default.xml -j 4
run configure-full -- cmake -S . -B ../build-full -DCMAKE_BUILD_TYPE=Release -DMINIINFER_WITH_URING=ON -DMINIINFER_WITH_SPDK=ON -DINFER_SPDK_ROOT=/opt/spdk -DMINIINFER_WITH_CUDA=ON -DNANO_WITH_CUDA=ON -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89
run build-full -- cmake --build ../build-full -j 4
run ctest-full -- ctest --test-dir ../build-full --output-on-failure --output-junit ../output/raw/ctest-full.xml -j 1
run pytest-audit -- python3 -m pytest -v -ra tests/vllm/test_audit.py --junitxml=../output/raw/pytest-audit.xml
run nano-original-cpu -- python3 tests/nanovllm/test_shared_inference.py --service ../build-full/bin/kvf-cache-service --worker ../build-full/bin/test_nano_remote_worker --device cpu
run nano-original-cuda -- python3 tests/nanovllm/test_shared_inference.py --service ../build-full/bin/kvf-cache-service --worker ../build-full/bin/test_nano_remote_worker --device cuda
run nano-evidence-cpu-corrected -- python3 ../output/repro/nano_evidence.py --device cpu
run nano-evidence-cuda -- python3 ../output/repro/nano_evidence.py --device cuda
run extract-nano -- python3 ../output/repro/extract_nano.py
run miniinfer-cross -- python3 ../output/repro/miniinfer_cross.py
run prepare-concurrent-model -- /usr/bin/python3 scripts/test_shared_kv_concurrent.py --prepare-model ../output/raw/tiny-llama
run concurrent-vllm -- /usr/bin/python3 ../output/repro/run_concurrent.py
run benchmark-qwen-uring -- /usr/bin/python3 ../output/repro/bench_three_paths.py --model "$task_model" --backend uring --tag benchmark-qwen-uring
run benchmark-qwen-spdk -- /usr/bin/python3 ../output/repro/bench_three_paths.py --model "$task_model" --backend spdk --tag benchmark-qwen-spdk
run vllm-faults-corrected -- /usr/bin/python3 ../output/repro/vllm_faults.py
run trace-uring -- strace -f -qq -e trace=io_uring_setup,io_uring_register,io_uring_enter,io_setup,io_submit,io_getevents,socket,connect,bind,openat -o ../output/raw/strace-uring.log ../build-full/bin/test_cache_service ../build-full/bin/kvf-cache-service uring
run trace-spdk-aio -- strace -f -qq -e trace=io_uring_setup,io_uring_register,io_uring_enter,io_setup,io_submit,io_getevents,socket,connect,bind,openat -o ../output/raw/strace-spdk-aio.log ../build-full/bin/test_cache_service ../build-full/bin/kvf-cache-service spdk
run summarize -- python3 ../output/repro/summarize.py
git rev-parse HEAD > ../output/raw/final-head.txt
git status --porcelain=v1 > ../output/raw/final-status.txt
