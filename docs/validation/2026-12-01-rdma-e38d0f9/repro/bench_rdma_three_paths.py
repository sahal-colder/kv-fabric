#!/usr/bin/env python3
"""Fresh empirical three-path vLLM benchmark. No imported measurements."""
import argparse, contextlib, csv, hashlib, json, math, os, pathlib, random, statistics, sys, time
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'source/scripts'),str(ROOT/'source/integrations/vllm')]
from bench_vllm_kv import process,await_ready,server,generate,get,token_sources,kvfabric_config,wait_kvf_idle,read_events
from kvfabric_vllm.bridge import Bridge,Spec
p=argparse.ArgumentParser();p.add_argument('--model',type=pathlib.Path,required=True);p.add_argument('--backend',choices=['uring','spdk'],required=True);p.add_argument('--tag',required=True);p.add_argument('--samples',type=int,default=30);p.add_argument('--network',choices=['tcp','rdma'],default='rdma')
a=p.parse_args();OUT=ROOT/'raw'/a.tag;OUT.mkdir()
model=str(a.model.resolve());config=json.loads((a.model/'config.json').read_text())
head=config.get('head_dim',config['hidden_size']//config['num_attention_heads'])
page_bytes=2*16*config['num_key_value_heads']*head*2*config['num_hidden_layers']
assert 0<page_bytes<=1048576 and page_bytes%4096==0
assets={}
for file in sorted(a.model.iterdir()):
    if file.suffix in ['.json','.safetensors']:
        digest=hashlib.sha256()
        with file.open('rb') as f:
            for chunk in iter(lambda:f.read(8*1024*1024),b''):digest.update(chunk)
        assets[file.name]=dict(sha256=digest.hexdigest(),bytes=file.stat().st_size)
checkpoint=hashlib.sha256(json.dumps(assets,sort_keys=True).encode()).hexdigest()
capacity=536870912;gpu_bytes=67108864
prefix=[100+i%200 for i in range(256)]
source=prefix+[301]
prompts=[prefix+[100+random.Random(120000+i).randrange(200)] + [100+random.Random(710000+i*1000+j).randrange(200) for j in range(256)] for i in range(a.samples)]
# Make the first suffix distinct between samples and the priming prompt.
for i,prompt in enumerate(prompts):prompt[256]=400+i
warms=[prefix+[600+k]+[100+j%200 for j in range(256)] for k in range(3)]
(OUT/'inputs.json').write_text(json.dumps(dict(prefix=prefix,source=source,prompts=prompts,warmups=warms),indent=2))
(OUT/'manifest.json').write_text(json.dumps(dict(model=model,assets=assets,checkpoint_id=checkpoint,backend=a.backend,network=a.network,rdma_scope='same-host stock RXE over dedicated veth; no physical HCA' if a.network=='rdma' else None,page_bytes=page_bytes,shared_capacity_bytes=capacity,gpu_kv_budget_bytes=gpu_bytes,prompt_tokens=513,prefix_tokens=256,output_tokens=8,concurrency=1,samples_per_mode=a.samples,rounds=2,warmups_per_server=3,mode_orders=[['full','local','shared'],['shared','local','full']],ttft_scope='HTTP request start to first SSE token',throughput_scope='sequential measured HTTP request burst; startup, priming, warmup and final publication drain excluded; asynchronous publication overlaps requests',cache_budget_scope='same GPU KV allocation and same reserved shared-service file capacity in every mode; full/local leave the service idle',source_scope='pre-existing model assets freshly hashed; all measurements produced in this run'),indent=2))
target=OUT/'cache.bin'
service_target=target
if a.backend=='spdk':
    with target.open('xb') as f:f.truncate(capacity)
    service_target=OUT/'spdk.json'
    service_target.write_text(json.dumps({'subsystems':[{'subsystem':'iobuf','config':[{'method':'iobuf_set_options','params':{'small_pool_count':1024,'large_pool_count':64}}]},{'subsystem':'bdev','config':[{'method':'bdev_set_options','params':{'bdev_io_pool_size':256,'bdev_io_cache_size':32}},{'method':'bdev_aio_create','params':{'name':'ValidationAio','filename':str(target),'block_size':4096}}]}]}))
cmd=[str(ROOT/'build/bin/kvf-cache-service'),'--backend',a.backend,'--target',str(service_target),'--transport',a.network,'--listen',('192.0.2.201:0' if a.network=='rdma' else '127.0.0.1:0'),'--page-bytes',str(page_bytes),'--capacity',str(capacity),'--depth','8','--io-workers','8','--write-workers','4','--completion-mode','threaded','--bdev','ValidationAio','--reactor-mask','0x1','--no-huge']
all_rows=[];bursts=[]
def counters(url,expected):
    for _ in range(60):
        metrics=get(url+'/metrics').decode();counts=token_sources(metrics)
        if sum(counts.values())==expected:return metrics,counts
        time.sleep(.1)
    raise AssertionError((counts,expected))
with process(cmd,os.environ.copy(),OUT/'service.log') as svc:
    await_ready(svc,OUT/'service.log',lambda:'READY ' in (OUT/'service.log').read_text(),10)
    ready=next(x for x in (OUT/'service.log').read_text().splitlines() if x.startswith('READY '));endpoint=ready.split()[1]
    probe=Bridge(str(ROOT/'build/src/integration/libkvf_vllm.so'),Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':endpoint,'network':a.network})
    (OUT/'runtime-service.json').write_text(json.dumps(dict(pid=svc.pid,ready=ready,initial=probe.store.stats()),indent=2))
    env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2')
    def options(folder,seed=False):
        return ['--no-enable-prefix-caching']+kvfabric_config(dict(library=str(ROOT/'build/src/integration/libkvf_vllm.so'),checkpoint_id=checkpoint,tenant='independent-benchmark',shared_store=dict(endpoint=endpoint,timeout_ms=5000,network=a.network),cuda_batch=True,save_prefix_tokens=256 if seed else 512,metrics_file=str(folder/'events.jsonl')))
    seed=OUT/'publisher';seed.mkdir()
    with server(model,seed/'vllm.log',544,gpu_bytes,1,options(seed,True),env) as url:
        seeded=generate(url,source,8);wait_kvf_idle(seed/'events.jsonl')
        (seed/'request.json').write_text(json.dumps(seeded,indent=2))
    # Publisher is gone before all measured consumers start.
    seed_stats=probe.store.stats();assert seed_stats['written_pages']==16,seed_stats
    (seed/'stats-after-exit.json').write_text(json.dumps(seed_stats,indent=2))
    for round_index,order in enumerate([['full','local','shared'],['shared','local','full']]):
        indices=list(range(round_index*a.samples//2,(round_index+1)*a.samples//2))
        for mode in order:
            folder=OUT/f'round{round_index+1}-{mode}';folder.mkdir()
            opts=options(folder) if mode=='shared' else ['--enable-prefix-caching' if mode=='local' else '--no-enable-prefix-caching']
            with server(model,folder/'vllm.log',544,gpu_bytes,1,opts,env) as url:
                processed=0
                if mode=='local':generate(url,source,8);processed+=len(source)
                for prompt in warms:generate(url,prompt,8);processed+=len(prompt)
                if mode=='shared':wait_kvf_idle(folder/'events.jsonl')
                before_metrics,before_sources=counters(url,processed)
                (folder/'metrics-before.txt').write_text(before_metrics)
                before=probe.store.stats();event_count=len(read_events(folder/'events.jsonl'))
                start=time.perf_counter_ns()
                rows=[]
                for i in indices:
                    row=generate(url,prompts[i],8);row.update(mode=mode,round=round_index+1,sample=i,backend=a.backend,network=a.network)
                    row['response_end_ns']=time.perf_counter_ns();rows.append(row)
                    with (folder/'requests.jsonl').open('a') as f:f.write(json.dumps(row)+'\n')
                end=time.perf_counter_ns()
                if mode=='shared':wait_kvf_idle(folder/'events.jsonl')
                after=probe.store.stats()
                after_metrics,after_sources=counters(url,processed+len(indices)*513)
                (folder/'metrics-after.txt').write_text(after_metrics)
                sources={k:after_sources.get(k,0)-before_sources.get(k,0) for k in set(before_sources)|set(after_sources)}
                events=read_events(folder/'events.jsonl')[event_count:]
                assert not any(e['event'] in ['load_failure','save_failure','save_skipped'] for e in events),events
                expected=dict(local_compute=len(rows)*(513 if mode=='full' else 257),local_cache_hit=len(rows)*(256 if mode=='local' else 0),external_kv_transfer=len(rows)*(256 if mode=='shared' else 0))
                assert all(sources.get(k,0)==v for k,v in expected.items()),(mode,sources,expected)
                reads=after['read_pages']-before['read_pages'];writes=after['written_pages']-before['written_pages'];reused=after['reused_pages']-before['reused_pages']
                assert reads==(len(rows)*16 if mode=='shared' else 0),(mode,reads)
                assert writes==(len(rows)*16 if mode=='shared' else 0),(mode,writes)
                burst=dict(mode=mode,round=round_index+1,backend=a.backend,network=a.network,n=len(rows),wall_s=(end-start)/1e9,req_s=len(rows)*1e9/(end-start),sources=sources,service_before=before,service_after=after,read_payload_bytes=reads*page_bytes,written_payload_bytes=writes*page_bytes,reused_put_payload_bytes=reused*page_bytes,events=events)
                (folder/'burst.json').write_text(json.dumps(burst,indent=2));bursts.append(burst)
                for row in rows:
                    row['computed_prefill_tokens']=513 if mode=='full' else 257
                    row['local_hit_tokens']=256 if mode=='local' else 0
                    row['shared_hit_tokens']=256 if mode=='shared' else 0
                    row['read_payload_bytes']=page_bytes*16 if mode=='shared' else 0
                    row['written_payload_bytes']=page_bytes*16 if mode=='shared' else 0
                all_rows.extend(rows)
                print(json.dumps({k:burst[k] for k in ['mode','round','n','req_s','sources','read_payload_bytes','written_payload_bytes']}),flush=True)
    probe.close()
references={r['sample']:r['output_ids'] for r in all_rows if r['mode']=='full'}
assert len(all_rows)==a.samples*3
for row in all_rows:
    assert row['output_ids']==references[row['sample']],row
    row['token_ids_match']=True
with (OUT/'requests.csv').open('w') as f:
    fields=['backend','network','mode','round','sample','request_id','prompt_sha256','prompt_tokens','ttft_ms','tpot_ms','start_monotonic_ns','first_token_monotonic_ns','response_end_ns','computed_prefill_tokens','local_hit_tokens','shared_hit_tokens','read_payload_bytes','written_payload_bytes','token_ids_match','output_ids']
    w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(all_rows)
summary=[]
for mode in ['full','local','shared']:
    rows=[r for r in all_rows if r['mode']==mode];times=sorted(r['ttft_ms'] for r in rows);b=[x for x in bursts if x['mode']==mode]
    summary.append(dict(backend=a.backend,network=a.network,mode=mode,n=len(rows),ttft_p50_ms=statistics.median(times),ttft_p95_ms=times[math.ceil(.95*len(times))-1],ttft_mean_ms=statistics.mean(times),req_s=len(rows)/sum(x['wall_s'] for x in b),read_payload_bytes=sum(x['read_payload_bytes'] for x in b),written_payload_bytes=sum(x['written_payload_bytes'] for x in b),all_output_token_ids_match=True))
(OUT/'summary.json').write_text(json.dumps(summary,indent=2));print(json.dumps(summary),flush=True)
