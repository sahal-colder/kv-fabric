#!/usr/bin/env python3
import json,os,pathlib,subprocess,sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'source/scripts'),str(ROOT/'source/integrations/vllm')]
from bench_vllm_kv import process,await_ready
from kvfabric_vllm.bridge import Bridge,Spec
OUT=ROOT/'raw/concurrent';OUT.mkdir()
cmd=[str(ROOT/'build/bin/kvf-cache-service'),'--backend','uring','--transport','rdma','--target',str(OUT/'cache.bin'),'--listen','192.0.2.201:0','--page-bytes','16384','--capacity','16777216','--depth','8']
with process(cmd,os.environ.copy(),OUT/'service.log') as svc:
    await_ready(svc,OUT/'service.log',lambda:'READY ' in (OUT/'service.log').read_text(),10)
    ready=next(x for x in (OUT/'service.log').read_text().splitlines() if x.startswith('READY '));assert 'transport=rdma' in ready
    endpoint=ready.split()[1]
    b=Bridge(str(ROOT/'build/src/integration/libkvf_vllm.so'),Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':endpoint,'network':'rdma'})
    (OUT/'service-before.json').write_text(json.dumps(b.store.stats(),indent=2))
    cmd=['/usr/bin/python3',str(ROOT/'repro/rdma_concurrent_entry.py'),'--endpoint',endpoint]
    result=subprocess.run(cmd,env=dict(os.environ,HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1'))
    (OUT/'service-after.json').write_text(json.dumps(b.store.stats(),indent=2));b.close();raise SystemExit(result.returncode)
