#!/bin/bash
set -euo pipefail
task_root=${1:?new absolute output directory}
task_model=${2:?absolute Qwen2.5-3B-Instruct directory}
case "$task_root" in /*) ;; *) exit 2;; esac
test ! -e "$task_root"
task_scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "$task_root/"{logs,raw,repro,environment}
cp -- "$task_scripts"/*.py "$task_scripts"/*.sh "$task_root/repro/"
git clone https://github.com/sahal-colder/kv-fabric.git "$task_root/source" > "$task_root/logs/clone.log" 2>&1
cd -- "$task_root/source"
git checkout --detach e38d0f96fde24875066dc17f8cad26b1a3b9ad5e >> ../logs/clone.log 2>&1
cmake -S . -B ../build -DCMAKE_BUILD_TYPE=Release -DMINIINFER_WITH_URING=ON -DMINIINFER_WITH_SPDK=ON -DINFER_SPDK_ROOT=/opt/spdk -DMINIINFER_WITH_CUDA=ON -DNANO_WITH_CUDA=ON -DMINIINFER_BUILD_VLLM_BRIDGE=ON -DMINIINFER_VLLM_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89 > ../logs/configure.log 2>&1
cmake --build ../build -j4 > ../logs/build.log 2>&1
pkexec /bin/bash ../repro/setup-rxe.sh "$task_root" &
task_setup_pid=$!
cleanup() { touch ../raw/stop-monitor ../raw/request-cleanup; wait "$task_setup_pid" || true; }
trap cleanup EXIT
for task_tick in $(seq 1 120); do
  test ! -f ../raw/rxe-ready.txt || break
  kill -0 "$task_setup_pid"
  sleep 1
done
test -f ../raw/rxe-ready.txt
python3 ../repro/monitor.py > ../logs/monitor.log 2>&1 &
for task_config in rdma-uring tcp-spdk rdma-spdk tcp-uring; do
  task_network=${task_config%-*}
  task_backend=${task_config#*-}
  python3 ../repro/run_logged.py --timeout 3600 "sweep-$task_config" -- /usr/bin/python3 ../repro/bench_concurrency.py --model "$task_model" --backend "$task_backend" --network "$task_network" --tag "sweep-$task_config"
done
for task_config in rdma-uring tcp-spdk rdma-spdk tcp-uring; do
  if python3 - "$task_config" <<'PY'
import json,pathlib,sys
r=json.loads((pathlib.Path('../raw')/('sweep-'+sys.argv[1])/'summary.json').read_text())
s={x['concurrency']:x for x in r if x['mode']=='shared'}
raise SystemExit(0 if s[32]['req_s']>1.05*s[16]['req_s'] else 1)
PY
  then
    task_network=${task_config%-*}; task_backend=${task_config#*-}
    python3 ../repro/run_logged.py --timeout 1800 "pressure-$task_config" -- /usr/bin/python3 ../repro/bench_pressure.py --model "$task_model" --backend "$task_backend" --network "$task_network" --tag "pressure-$task_config" --samples 512
  fi
done
python3 - <<'PY'
import json,pathlib
p=pathlib.Path('../raw');selected=[n.removeprefix('pressure-') for n in ['pressure-rdma-uring','pressure-tcp-spdk','pressure-rdma-spdk','pressure-tcp-uring'] if (p/n/'summary.json').exists()]
(p/'pressure-complete.json').write_text(json.dumps(dict(selected=selected,complete=True)))
PY
python3 ../repro/finalize_after_measurements.py > ../logs/finalize.log 2>&1
