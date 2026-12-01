#!/usr/bin/env python3
"""Closed-loop client concurrency sweep; fixed model runner and memory budgets."""
import argparse,contextlib,csv,hashlib,json,math,os,pathlib,random,re,statistics,sys,threading,time
from concurrent.futures import ThreadPoolExecutor,as_completed
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'source/scripts'),str(ROOT/'source/integrations/vllm')]
from bench_vllm_kv import process,await_ready,server,get,HTTP,token_sources,kvfabric_config,wait_kvf_idle,read_events,reset_gpu_cache,free_port
from kvfabric_vllm.bridge import Bridge,Spec
import urllib.request
def dump(path,value):path.write_text(json.dumps(value,indent=2)+'\n')
def metric(text,name):
    return sum(float(line.rsplit(' ',1)[1]) for line in text.splitlines() if line.startswith(name+'{') or line.startswith(name+' '))
def percentiles(v):
    values=sorted(v)
    return {f'p{p}':values[math.ceil(p*len(values)/100)-1] if values else None for p in [50,95,99]}
def generate(url,ids,new=8):
    body=json.dumps(dict(model='kvf-bench',prompt=ids,max_tokens=new,temperature=0,ignore_eos=True,seed=123,stream=True,return_token_ids=True,stream_options={'include_usage':True})).encode()
    req=urllib.request.Request(url+'/v1/completions',body,{'Content-Type':'application/json'})
    start=time.monotonic_ns();stamps=[];output=[];chunks=[];request_id=None;usage=None
    with HTTP.open(req,timeout=240) as response:
        for line in response:
            if not line.startswith(b'data: ') or line.startswith(b'data: [DONE]'):continue
            event=json.loads(line[6:]);request_id=event['id'];usage=event.get('usage') or usage
            for choice in event.get('choices',[]):
                tokens=choice.get('token_ids') or []
                if tokens:stamps.append(time.monotonic_ns());chunks.append(len(tokens));output.extend(tokens)
    end=time.monotonic_ns()
    if len(output)!=new:raise RuntimeError(f'{request_id}: expected {new} output IDs, got {len(output)}')
    return dict(request_id=request_id,prompt_tokens=len(ids),output_ids=output,prompt_sha256=hashlib.sha256(json.dumps(ids,separators=(',',':')).encode()).hexdigest(),start_monotonic_ns=start,first_token_monotonic_ns=stamps[0],response_end_ns=end,ttft_ms=(stamps[0]-start)/1e6,e2e_ms=(end-start)/1e6,tpot_ms=(stamps[-1]-stamps[0])/1e6/(new-1),output_chunk_sizes=chunks,usage=usage,prompt_cached_tokens=(usage or {}).get('prompt_tokens_details',{}).get('cached_tokens') if (usage or {}).get('prompt_tokens_details') else None)
def wait_metrics(url,prompt_total,completed_requests):
    for _ in range(100):
        text=get(url+'/metrics').decode();sources=token_sources(text)
        if metric(text,'vllm:request_success_total')>=completed_requests and sum(sources.values())>=prompt_total:return text,sources
        time.sleep(.1)
    raise AssertionError(('metrics did not catch up',prompt_total,sources))
class Sampler:
    def __init__(self,url,path):self.url=url;self.path=path;self.stop=threading.Event();self.rows=[]
    def run(self):
        with self.path.open('w') as f:
            while not self.stop.is_set():
                try:
                    text=get(self.url+'/metrics').decode();row=dict(monotonic_ns=time.monotonic_ns(),running=metric(text,'vllm:num_requests_running'),waiting=metric(text,'vllm:num_requests_waiting'),gpu_kv_usage=metric(text,'vllm:kv_cache_usage_perc'),preemptions=metric(text,'vllm:num_preemptions_total'));self.rows.append(row);f.write(json.dumps(row)+'\n');f.flush()
                except Exception as e:f.write(json.dumps({'error':repr(e)})+'\n')
                self.stop.wait(.25)
    def __enter__(self):self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start();return self
    def __exit__(self,*args):self.stop.set();self.thread.join(timeout=5)
def main(a):
    OUT=ROOT/'raw'/a.tag;OUT.mkdir();model=str(a.model.resolve());assets={}
    for file in sorted(a.model.iterdir()):
        if file.suffix not in ['.json','.safetensors']:continue
        h=hashlib.sha256()
        with file.open('rb') as f:
            for chunk in iter(lambda:f.read(8*1024*1024),b''):h.update(chunk)
        assets[file.name]=dict(sha256=h.hexdigest(),bytes=file.stat().st_size)
    checkpoint=hashlib.sha256(json.dumps(assets,sort_keys=True).encode()).hexdigest()
    cfg=json.loads((a.model/'config.json').read_text());page_bytes=2*16*cfg['num_key_value_heads']*(cfg['hidden_size']//cfg['num_attention_heads'])*2*cfg['num_hidden_layers'];assert page_bytes==589824
    gpu_bytes=536870912;capacity=536870912;runner_max=32
    concurrencies=[1,4,8,16,32] if not a.smoke else [16,32]
    rounds=2 if not a.smoke else 1
    prefix=[100+i%200 for i in range(256)];seed=prefix+[301]
    max_n=max(a.samples,a.baseline_samples,64)
    prompts=[prefix+[1000+i]+[100+random.Random(710000+i*1000+j).randrange(200) for j in range(256)] for i in range(max_n)]
    warms=[prefix+[5000+i]+[100+j%200 for j in range(256)] for i in range(64)]
    dump(OUT/'inputs.json',dict(seed=seed,prompts=prompts,warmups=warms))
    dump(OUT/'manifest.json',dict(model=model,assets=assets,checkpoint_id=checkpoint,backend=a.backend,network=a.network,page_bytes=page_bytes,gpu_kv_budget_bytes=gpu_bytes,shared_capacity_bytes=capacity,model_runner_max_num_seqs=runner_max,client_concurrencies=concurrencies,samples_per_cell=a.samples,baseline_samples=a.baseline_samples,rounds=rounds,output_tokens=8,prompt_tokens=513,prefix_tokens=256,mode_orders=[['full','local','shared'],['shared','local','full']],concurrency_orders=[concurrencies,list(reversed(concurrencies))],scheduler_token_budget=2048,eager=True,batch_invariant=True,scope='same-host RXE loopback when network=rdma; no physical HCA; vLLM HTTP remains TCP',cache_reset='restart storage service and reset local GPU APC before every concurrency cell; same exact measured inputs across cells',throughput_scope='continuous closed-loop HTTP request window; setup, seed, warmup, monitoring teardown and final publication drain excluded',samples_scope='baseline client concurrency1 has fewer samples; all candidate concurrencies4-32 have equal samples'))
    host='192.0.2.201' if a.network=='rdma' else '127.0.0.1';port=free_port();endpoint=f'{host}:{port}'
    cache=OUT/'runtime-cache.bin';config=OUT/'spdk.json'
    if a.backend=='spdk':
        with cache.open('xb') as f:f.truncate(capacity)
        dump(config,{'subsystems':[{'subsystem':'iobuf','config':[{'method':'iobuf_set_options','params':{'small_pool_count':1024,'large_pool_count':64}}]},{'subsystem':'bdev','config':[{'method':'bdev_set_options','params':{'bdev_io_pool_size':256,'bdev_io_cache_size':32}},{'method':'bdev_aio_create','params':{'name':'ConcurrencyAio','filename':str(cache),'block_size':4096}}]}]})
    @contextlib.contextmanager
    def cache_service(folder):
        cmd=[str(ROOT/'build/bin/kvf-cache-service'),'--backend',a.backend,'--transport',a.network,'--target',str(config if a.backend=='spdk' else cache),'--listen',endpoint,'--page-bytes',str(page_bytes),'--capacity',str(capacity),'--depth','8','--io-workers','8','--write-workers','4','--completion-mode','threaded','--bdev','ConcurrencyAio','--reactor-mask','0x1','--no-huge']
        log=folder/'service.log'
        with process(cmd,os.environ.copy(),log) as child:
            await_ready(child,log,lambda:'READY ' in log.read_text(),15)
            ready=next(x for x in log.read_text().splitlines() if x.startswith('READY '));assert 'transport='+a.network in ready
            yield child
    lib=str(ROOT/'build/src/integration/libkvf_vllm.so')
    probe=Bridge(lib,Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':endpoint,'network':a.network,'timeout_ms':5000})
    all_rows=[];bursts=[]
    env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2')
    for round_index in range(rounds):
        order=['full','local','shared'] if round_index==0 else ['shared','local','full']
        for mode in order:
            folder=OUT/f'round{round_index+1}-{mode}';folder.mkdir();bootstrap=folder/'bootstrap';bootstrap.mkdir();events_file=folder/'events.jsonl'
            options=['--enable-prompt-tokens-details']
            if mode=='shared':options+=['--no-enable-prefix-caching']+kvfabric_config(dict(library=lib,checkpoint_id=checkpoint,tenant='concurrency-sweep',shared_store=dict(endpoint=endpoint,timeout_ms=5000,network=a.network),cuda_batch=True,save_prefix_tokens=512,metrics_file=str(events_file)))
            else:options+=['--enable-prefix-caching' if mode=='local' else '--no-enable-prefix-caching']
            with contextlib.ExitStack() as stack:
                bootstrap_stack=contextlib.ExitStack();stack.callback(bootstrap_stack.close);bootstrap_stack.enter_context(cache_service(bootstrap))
                url=stack.enter_context(server(model,folder/'vllm.log',544,gpu_bytes,runner_max,options,env));bootstrap_stack.close()
                processed=0;completed_requests=0
                for concurrency in (concurrencies if round_index==0 else list(reversed(concurrencies))):
                    cell=folder/f'c{concurrency}';cell.mkdir();total=a.baseline_samples if concurrency==1 else a.samples
                    if a.smoke:total=32
                    indices=list(range(round_index*total//rounds,(round_index+1)*total//rounds));n=len(indices)
                    with cache_service(cell):
                        if mode=='local':reset_gpu_cache(url)
                        prime=generate(url,seed);processed+=len(seed);completed_requests+=1;dump(cell/'seed.json',prime)
                        if mode=='shared':wait_kvf_idle(events_file)
                        with ThreadPoolExecutor(max_workers=concurrency) as pool:
                            list(pool.map(lambda ids:generate(url,ids),warms[:max(4,2*concurrency)]));processed+=len(warms[:max(4,2*concurrency)])*513;completed_requests+=len(warms[:max(4,2*concurrency)])
                            if mode=='shared':wait_kvf_idle(events_file)
                            before_metrics,before_sources=wait_metrics(url,processed,completed_requests);(cell/'metrics-before.txt').write_text(before_metrics)
                            before=probe.store.stats();event_start=len(read_events(events_file));sampled=Sampler(url,cell/'scheduler-samples.jsonl')
                            rows=[];errors=[]
                            with sampled:
                                start=time.monotonic_ns();futures={pool.submit(generate,url,prompts[i]):i for i in indices}
                                with (cell/'requests.jsonl').open('w') as raw:
                                    for future in as_completed(futures):
                                        i=futures[future]
                                        try:row=future.result();row.update(backend=a.backend,network=a.network,mode=mode,round=round_index+1,concurrency=concurrency,sample=i,status='ok');rows.append(row)
                                        except Exception as e:row=dict(backend=a.backend,network=a.network,mode=mode,round=round_index+1,concurrency=concurrency,sample=i,status='error',error=repr(e));errors.append(row)
                                        raw.write(json.dumps(row)+'\n');raw.flush()
                                end=time.monotonic_ns()
                            if mode=='shared':wait_kvf_idle(events_file)
                            after=probe.store.stats();processed+=n*513;completed_requests+=n
                            after_metrics,after_sources=wait_metrics(url,processed,completed_requests);(cell/'metrics-after.txt').write_text(after_metrics)
                        events=read_events(events_file)[event_start:];sources={k:after_sources.get(k,0)-before_sources.get(k,0) for k in set(before_sources)|set(after_sources)}
                        burst=dict(backend=a.backend,network=a.network,mode=mode,round=round_index+1,concurrency=concurrency,n=n,successful_requests=len(rows),failed_requests=len(errors),wall_s=(end-start)/1e9,req_s=len(rows)*1e9/(end-start),output_tokens_s=len(rows)*8*1e9/(end-start),ttft_ms=percentiles([r['ttft_ms'] for r in rows]),e2e_ms=percentiles([r['e2e_ms'] for r in rows]),sources=sources,preemptions=metric(after_metrics,'vllm:num_preemptions_total')-metric(before_metrics,'vllm:num_preemptions_total'),sampled_running_max=max((r['running'] for r in sampled.rows),default=0),sampled_waiting_max=max((r['waiting'] for r in sampled.rows),default=0),sampled_kv_usage_max=max((r['gpu_kv_usage'] for r in sampled.rows),default=0),service_before=before,service_after=after,read_payload_bytes=(after['read_pages']-before['read_pages'])*page_bytes,written_payload_bytes=(after['written_pages']-before['written_pages'])*page_bytes,reused_put_payload_bytes=(after['reused_pages']-before['reused_pages'])*page_bytes,cache_evictions=after['evictions']-before['evictions'],load_failures=sum(e['event']=='load_failure' for e in events),save_failures=sum(e['event']=='save_failure' for e in events),save_skipped_events=sum(e['event']=='save_skipped' for e in events),event_count=len(events),event_start=event_start,errors=errors)
                        assert after['boot']==before['boot']
                        dump(cell/'result.json',burst);bursts.append(burst)
                        for row in rows:
                            ev=[e for e in events if e.get('request_id','').startswith(row['request_id']+'-')]
                            row.update(shared_hit_tokens=sum(e['tokens'] for e in ev if e['event']=='hit'),published_tokens=sum(e['tokens'] for e in ev if e['event']=='stored'),load_failures=sum(e['event']=='load_failure' for e in ev),save_failures=sum(e['event']=='save_failure' for e in ev),save_skipped_events=sum(e['event']=='save_skipped' for e in ev))
                        all_rows.extend(rows);print(json.dumps({k:burst[k] for k in ['backend','network','mode','round','concurrency','n','req_s','ttft_ms','sources','preemptions','save_skipped_events','load_failures','failed_requests']}),flush=True)
                        if errors:raise AssertionError(errors)
    probe.close()
    refs={}
    for row in all_rows:
        if row['mode']=='full':
            key=row['prompt_sha256']
            if key in refs:assert refs[key]==row['output_ids'],row
            else:refs[key]=row['output_ids']
    for row in all_rows:assert row['output_ids']==refs[row['prompt_sha256']],row;row['token_ids_match']=True
    with (OUT/'requests.csv').open('w') as f:
        fields=list(dict.fromkeys(k for r in all_rows for k in r));w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows({k:json.dumps(v,separators=(',',':')) if isinstance(v,(dict,list)) else v for k,v in r.items()} for r in all_rows)
    summary=[]
    for mode in ['full','local','shared']:
        for c in concurrencies:
            rows=[r for r in all_rows if r['mode']==mode and r['concurrency']==c];b=[r for r in bursts if r['mode']==mode and r['concurrency']==c]
            summary.append(dict(backend=a.backend,network=a.network,mode=mode,concurrency=c,n=len(rows),req_s=len(rows)/sum(x['wall_s'] for x in b),output_tokens_s=len(rows)*8/sum(x['wall_s'] for x in b),ttft_ms=percentiles([r['ttft_ms'] for r in rows]),e2e_ms=percentiles([r['e2e_ms'] for r in rows]),preemptions=sum(x['preemptions'] for x in b),sources={key:sum(x['sources'].get(key,0) for x in b) for key in ['local_compute','local_cache_hit','external_kv_transfer']},read_payload_bytes=sum(x['read_payload_bytes'] for x in b),written_payload_bytes=sum(x['written_payload_bytes'] for x in b),save_skipped_events=sum(x['save_skipped_events'] for x in b),save_failures=sum(x['save_failures'] for x in b),load_failures=sum(x['load_failures'] for x in b),http_failures=sum(x['failed_requests'] for x in b),sampled_running_max=max(x['sampled_running_max'] for x in b),sampled_waiting_max=max(x['sampled_waiting_max'] for x in b),sampled_kv_usage_max=max(x['sampled_kv_usage_max'] for x in b),all_token_ids_match=True))
    dump(OUT/'summary.json',summary);print(json.dumps(summary),flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--model',type=pathlib.Path,required=True);p.add_argument('--backend',choices=['uring','spdk'],required=True);p.add_argument('--network',choices=['tcp','rdma'],required=True);p.add_argument('--tag',required=True);p.add_argument('--samples',type=int,default=256);p.add_argument('--baseline-samples',type=int,default=64);p.add_argument('--smoke',action='store_true');main(p.parse_args())
