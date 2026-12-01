#!/usr/bin/env python3
import json,pathlib,subprocess,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
configs=['rdma-uring','tcp-spdk','rdma-spdk','tcp-uring']
for _ in range(3600):
    commands=[json.loads(s) for s in (ROOT/'commands.jsonl').read_text().splitlines()]
    complete={r['name']:r for r in commands if r['name'].startswith('sweep-')}
    if any(r['exit_code'] for r in complete.values()):raise RuntimeError('a formal sweep failed; pressure tests not started')
    if all('sweep-'+name in complete for name in configs):break
    time.sleep(2)
else:raise TimeoutError('formal sweeps did not complete')
selected=[]
for name in configs:
    rows=json.loads((ROOT/'raw'/('sweep-'+name)/'summary.json').read_text());shared={r['concurrency']:r for r in rows if r['mode']=='shared'}
    # A rising last point needs a queue-pressure recheck, rather than an
    # unsupported claim that the last tested concurrency is globally optimal.
    if shared[32]['req_s']>1.05*shared[16]['req_s']:selected.append(name)
(ROOT/'raw/pressure-selection.json').write_text(json.dumps({'criterion':'shared-hit QPS at32 exceeds16 by more than5%; recheck client32/64 with runner fixed32','selected':selected},indent=2))
for name in selected:
    network,backend=name.split('-');cmd=['python3',str(ROOT/'repro/run_logged.py'),'--timeout','1800','pressure-'+name,'--','/usr/bin/python3',str(ROOT/'repro/bench_pressure.py'),'--model','/home/wty/Infra/.kvfabric-local/native-linux-final/20261125T153218+0800/models/Qwen2.5-3B-Instruct','--backend',backend,'--network',network,'--tag','pressure-'+name,'--samples','512']
    result=subprocess.run(cmd);assert result.returncode==0,(name,result.returncode)
(ROOT/'raw/pressure-complete.json').write_text(json.dumps({'selected':selected,'complete':True},indent=2))
print('Paired pressure rechecks complete',selected,flush=True)
