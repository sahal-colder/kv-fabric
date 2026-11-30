"""Original/candidate comparison with the same 2-prefix capacity workload."""
import sys,os,time,json,traceback,hashlib
from pathlib import Path
from contextlib import ExitStack
import argparse, random
ROOT=Path(__file__).resolve().parents[2]
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--model',required=True)
p.add_argument('--build',type=Path,required=True)
p.add_argument('--out',type=Path,required=True)
p.add_argument('--reference',type=Path,help='Previously recorded recompute requests.json; otherwise recompute all 30 prompts')
p.add_argument('--suite',choices=['cpu-apc','disk'],default='cpu-apc')
p.add_argument('--baseline-repo',type=Path,help='Required for the original disk arm')
a=p.parse_args()
if a.suite=='disk' and a.baseline_repo is None:p.error('--suite disk requires --baseline-repo')
SRC=ROOT;OLD=a.baseline_repo.resolve() if a.baseline_repo else ROOT;B=a.build.resolve()
sys.path.insert(0,str(SRC/'scripts'))
from bench_vllm_kv import server,directory,kvfabric_config,read_events,wait_kvf_idle,wait_kvf_publication,get,token_sources
from metrics_common import generate
OUT=a.out.resolve();OUT.mkdir(parents=True,exist_ok=False)
MODEL=a.model
cases=[]
for seed_group in [1,2]:
 rng=random.Random(123+16384*100000+8192+seed_group*10000000000)
 prefix=[100+rng.randrange(20000) for _ in range(8192)]
 prompts=[prefix+[100+rng.randrange(20000) for _ in range(8192)] for _ in range(30)]
 warm=[prefix+[100+rng.randrange(20000) for _ in range(8192)] for _ in range(3)]
 cases.append(dict(prefix=prefix,prompts=prompts,warm=warm))
prompts=[cases[i%2]['prompts'][i//2] for i in range(30)]
refs={}
if a.reference:
 refs={x['prompt_sha256']:x['output_ids'] for x in json.loads(a.reference.read_text()) if x['mode']=='recompute' and x['status']=='complete'}
else:
 env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',OMP_NUM_THREADS='2')
 with server(MODEL,OUT/'reference-vllm.log',16416,805306368,4,['--no-enable-prefix-caching'],env) as url:
  reference=[]
  for index,prompt in enumerate(prompts):
   row=generate(url,prompt,16);row.update(mode='recompute',status='complete',index=index)
   reference.append(row);refs[row['prompt_sha256']]=row['output_ids']
   (OUT/'reference-requests.json').write_text(json.dumps(reference,indent=2))
for prompt in prompts:
 assert hashlib.sha256(json.dumps(prompt,separators=(',',':')).encode()).hexdigest() in refs
MODES=['fixed_serial_apc','pipeline_apc','native_cpu_offload'] if a.suite=='cpu-apc' else ['original_disk','pipeline_disk16']
ALL=[];CELLS=[];STATUS={}
def write(p,x):p.write_text(json.dumps(x,indent=2))
write(OUT/'workload.json',dict(input_tokens=16384,output_tokens=16,shared_tokens=8192,prefix_groups=2,concurrency=1,prompts=prompts))
for round in [1,2]:
 for mode in (MODES if round==1 else list(reversed(MODES))):
  folder=OUT/f'r{round}-{mode}';folder.mkdir();events=folder/'kvfabric.jsonl';print('START',folder.name,flush=True)
  try:
   with ExitStack() as stack:
    pipeline=mode.startswith('pipeline');apc=a.suite=='cpu-apc'
    if mode=='native_cpu_offload':options=['--enable-prefix-caching','--kv-offloading-backend','native','--kv-offloading-size','1.5']
    else:
     addr=stack.enter_context(directory(B/'bin/kvfabricd',folder/'directory.log',3000))
     extra=dict(library=str(B/'src/integration/libkvf_vllm.so'),control=addr,cache_pages=2730,load_timeout_ms=30000,lookup_timeout_ms=3000,metrics_file=str(events),cuda_batch=True,cuda_load_pipeline=pipeline,save_prefix_tokens=8192)
     if a.suite=='disk':
      cache=folder/'private-disk';cache.mkdir();extra.update(disk_dir=str(cache),io_depth=16 if pipeline else 4)
     options=['--enable-prefix-caching' if apc else '--no-enable-prefix-caching',*kvfabric_config(extra)]
    package=OLD if mode.startswith('original') else SRC
    env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2',MAX_JOBS='2',KVF_PERF_TRACE='1',PYTHONPATH=str(package/'integrations/vllm'))
    url=stack.enter_context(server(MODEL,folder/'vllm.log',16416,805306368,4,options,env))
    generate(url,[100+i for i in range(64)],4)
    for w in cases:
     x=generate(url,w['prefix'],2)
     if mode!='native_cpu_offload':wait_kvf_publication(events,x['request_id'],8192);wait_kvf_idle(events)
    for i in range(4):
     generate(url,cases[i%2]['warm'][i//2],16)
     if mode!='native_cpu_offload':wait_kvf_idle(events)
    before_text=get(url+'/metrics').decode();(folder/'metrics-before.txt').write_text(before_text);before=token_sources(before_text);n=len(read_events(events))
    rows=[];begin=time.monotonic_ns()
    for index in range((round-1)*15,round*15):
     x=generate(url,prompts[index],16);x.update(status='complete',mode=mode,round=round,index=index,token_ids_verified=x['output_ids']==refs.get(x['prompt_sha256']))
     x['expected_output_ids']=refs.get(x['prompt_sha256']);rows.append(x);write(folder/'requests.json',rows);assert x['token_ids_verified'];print('REQUEST',folder.name,index+1,'verified',flush=True)
     write(folder/'requests.json',rows)
    end=time.monotonic_ns()
    if mode!='native_cpu_offload':wait_kvf_idle(events)
    after_text=get(url+'/metrics').decode();(folder/'metrics-after.txt').write_text(after_text);after=token_sources(after_text);ev=read_events(events)[n:]
    for x in rows:
     own=[e for e in ev if e.get('request_id','').startswith(x['request_id']+'-')]
     x['external_hit_tokens']=sum(e.get('tokens',0) for e in own if e['event']=='hit')
     x['load_total_ms']=sum((e['end_ns']-e['begin_ns'])/1e6 for e in own if e['event']=='load_total') if mode!='native_cpu_offload' else None
     x['output_sha256']=hashlib.sha256(json.dumps(x['output_ids'],separators=(',',':')).encode()).hexdigest()
     if a.suite=='disk':assert x['external_hit_tokens']==8192
    wall=(end-begin)/1e9;cell=dict(mode=mode,round=round,completed=15,wall_s=wall,qps=15/wall,output_tokens_s=240/wall,load_failures=sum(e['event']=='load_failure' for e in ev),save_failures=sum(e['event']=='save_failure' for e in ev),save_skipped=sum(e['event']=='save_skipped' for e in ev),token_sources={k:v-before.get(k,0) for k,v in after.items()})
    assert not cell['load_failures'] and not cell['save_failures'];CELLS.append(cell);ALL.extend(rows);write(folder/'requests.json',rows);write(folder/'cell.json',cell);write(OUT/'requests.json',ALL);write(OUT/'cells.json',CELLS)
   STATUS[folder.name]='complete';print('COMPLETE',folder.name,'qps',cell['qps'],flush=True)
  except Exception as e:
   STATUS[folder.name]=repr(e);(folder/'failure.txt').write_text(traceback.format_exc());print('FAILED',folder.name,repr(e),flush=True)
  write(OUT/'status.json',STATUS)
assert len(ALL)==len(MODES)*30 and all(x=='complete' for x in STATUS.values()),STATUS
write(OUT/'validation.json',dict(measured_requests=len(ALL),output_ids_verified=len(ALL),mismatches=0,windows=len(CELLS),round_order_reversed=True))
print('FINISHED',len(ALL),'requests verified',flush=True)
