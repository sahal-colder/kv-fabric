#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
ROOT=pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'source/scripts'))
from bench_vllm_kv import process, await_ready
sys.path.insert(0,str(ROOT/'source/integrations/vllm'))
from kvfabric_vllm.bridge import Bridge,Spec
OUT=ROOT/'output/raw/concurrent'
OUT.mkdir()
cmd=[str(ROOT/'build-full/bin/kvf-cache-service'),'--backend','uring','--target',str(OUT/'cache.bin'),
     '--listen','127.0.0.1:0','--page-bytes','16384','--capacity','16777216','--depth','8']
log=OUT/'service.log'
with process(cmd,os.environ.copy(),log) as service:
    await_ready(service,log,lambda:'READY ' in log.read_text(),10)
    ready=next(x for x in log.read_text().splitlines() if x.startswith('READY '))
    endpoint=ready.split()[1]
    b=Bridge(str(ROOT/'build-full/src/integration/libkvf_vllm.so'),Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':endpoint})
    (OUT/'service-before.json').write_text(json.dumps(b.store.stats(),indent=2))
    command=['/usr/bin/python3',str(ROOT/'source/scripts/test_shared_kv_concurrent.py'),
        '--model',str(ROOT/'output/raw/tiny-llama'),'--endpoint',endpoint,'--build',str(ROOT/'build-full'),'--out',str(OUT/'test')]
    (OUT/'command.json').write_text(json.dumps(command,indent=2))
    result=subprocess.run(command,env=dict(os.environ,HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1'))
    (OUT/'service-after.json').write_text(json.dumps(b.store.stats(),indent=2));b.close()
    raise SystemExit(result.returncode)
