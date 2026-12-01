#!/usr/bin/env python3
import csv,json,pathlib
ROOT=pathlib.Path(__file__).resolve().parents[2];out=ROOT/'output/raw';rows=[];pages=[]
for dev in ['cpu','cuda']:
    processes={};stdin={}
    for line in (out/('nano-'+dev)/'transcript.jsonl').read_text().splitlines():
        e=json.loads(line);pid=e['pid']
        if e['event']=='start':processes[pid]=e['command']
        elif e['event']=='stdin':stdin[pid]=e['line']
        elif e['event']=='stdout' and e['line'].startswith('{'):
            r=json.loads(e['line']);cmd=processes[pid]
            row=dict(device=dev,pid=pid,mode=cmd[4],endpoint=cmd[5],tenant=cmd[6],input_command=stdin.get(pid),**r)
            rows.append({k:json.dumps(v,separators=(',',':')) if isinstance(v,(list,dict)) else v for k,v in row.items()})
            for i,h in enumerate(r.get('kv_page_hashes',[])):pages.append(dict(device=dev,pid=pid,mode=cmd[4],tenant=cmd[6],page=i,sha256=h))
for name,values in [('nano-inference.csv',rows),('nano-page-hashes.csv',pages)]:
    fields=list(dict.fromkeys(k for row in values for k in row))
    with (out/name).open('w') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(values)
cold={d:next(r for r in rows if r['device']==d and r['mode']=='cold' and r['prompt_tokens']==32) for d in ['cpu','cuda']}
cpu,gpu=(json.loads(cold[d]['kv_page_hashes']) for d in ['cpu','cuda'])
result=dict(output_ids_identical=cold['cpu']['tokens']==cold['cuda']['tokens'],exact_page_hashes_identical=cpu==gpu,matching_pages=sum(x==y for x,y in zip(cpu,gpu)),pages=len(cpu),cpu_pid=cold['cpu']['pid'],cuda_pid=cold['cuda']['pid'],cpu_hashes=cpu,cuda_hashes=gpu,scope='cross-device cold-result observation only; within-device shared reuse is checked independently')
(out/'nano-cross-device.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
