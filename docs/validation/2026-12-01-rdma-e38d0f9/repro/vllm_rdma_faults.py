#!/usr/bin/env python3
import csv,hashlib,json,os,pathlib,sys,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'source/scripts'),str(ROOT/'source/integrations/vllm')]
from bench_vllm_kv import process,await_ready,server,generate,get,kvfabric_config,wait_kvf_idle,read_events
from kvfabric_vllm.bridge import Bridge,Spec
OUT=ROOT/'raw/vllm-faults';OUT.mkdir();model=ROOT/'raw/tiny-llama'
lib=str(ROOT/'build/src/integration/libkvf_vllm.so');checkpoint=hashlib.sha256((model/'model.safetensors').read_bytes()).hexdigest()
tokens=[100+i%200 for i in range(513)];capacity=16777216;target=OUT/'cache.bin'
cmd=[str(ROOT/'build/bin/kvf-cache-service'),'--backend','uring','--target',str(target),'--transport','rdma','--listen','192.0.2.201:0','--page-bytes','16384','--capacity',str(capacity),'--depth','8']
env=dict(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2')
results={}
def save(): (OUT/'results.json').write_text(json.dumps(results,indent=2))
with process(cmd,os.environ.copy(),OUT/'service.log') as svc:
    await_ready(svc,OUT/'service.log',lambda:'READY ' in (OUT/'service.log').read_text(),10)
    endpoint=next(l for l in (OUT/'service.log').read_text().splitlines() if l.startswith('READY ')).split()[1]
    probe=Bridge(lib,Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':endpoint,'network':'rdma'})
    def opts(folder,publish=False,tenant='faults'):
        return ['--no-enable-prefix-caching']+kvfabric_config(dict(library=lib,checkpoint_id=checkpoint,tenant=tenant,shared_store=dict(endpoint=endpoint,timeout_ms=1000,network='rdma'),cuda_batch=True,verify_gpu=True,disable_save=not publish,save_prefix_tokens=512,snapshot_export_dir=str(folder/'export') if publish else None,metrics_file=str(folder/'events.jsonl')))
    cold=OUT/'cold';cold.mkdir()
    with server(str(model),cold/'vllm.log',544,16777216,1,['--no-enable-prefix-caching'],env) as url:
        results['reference']=generate(url,tokens,8);save()
    pub=OUT/'publisher';pub.mkdir()
    with server(str(model),pub/'vllm.log',544,16777216,1,opts(pub,True),env) as url:
        results['published']=generate(url,tokens,8);wait_kvf_idle(pub/'events.jsonl');save()
    spec=json.loads((pub/'export/spec.json').read_text());page_bytes=spec['layers']*spec['layer_bytes']
    exported=(pub/'export/kv.bin').read_bytes();assert len(exported)==32*page_bytes
    results['actual_client_page_bytes']=page_bytes
    hashes=[hashlib.sha256(exported[i*page_bytes:(i+1)*page_bytes]).hexdigest() for i in range(32)]
    disk_hashes=[]
    with target.open('rb') as f:
        for offset in range(0,target.stat().st_size,20480):
            f.seek(offset);header=f.read(4096)
            if header[:7]==b'MIFSSD3':disk_hashes.append(hashlib.sha256(f.read(page_bytes)).hexdigest())
    assert sorted(hashes)==sorted(disk_hashes)
    with (OUT/'kv-page-hashes.csv').open('w') as f:
        w=csv.writer(f);w.writerow(['logical_page','export_sha256','matches_one_service_record'])
        w.writerows((i,h,True) for i,h in enumerate(hashes))
    results['published_gpu_pages_equal_service_payloads']=32;save()
    miss=OUT/'namespace-miss';miss.mkdir()
    with server(str(model),miss/'vllm.log',544,16777216,1,opts(miss,tenant='different'),env) as url:
        results['namespace_miss']=generate(url,tokens,8)
        (miss/'metrics.txt').write_text(get(url+'/metrics').decode());save()
    consumer=OUT/'consumer';consumer.mkdir()
    with server(str(model),consumer/'vllm.log',544,16777216,1,opts(consumer),env) as url:
        results['hit_after_publisher_exit']=generate(url,tokens,8)
        before=probe.store.stats();results['service_before_corrupt']=before;save()
        with target.open('r+b',buffering=0) as f:
            for offset in range(0,target.stat().st_size,20480):
                f.seek(offset);header=f.read(4096)
                if header[:7]==b'MIFSSD3':
                    f.seek(offset+4096);v=f.read(1);f.seek(offset+4096);f.write(bytes([v[0]^1]));os.fsync(f.fileno());break
            else:raise AssertionError('no record')
        results['corrupted_payload_offset']=offset+4096
        results['corrupt_read_recompute']=generate(url,tokens,8);after=probe.store.stats();results['service_after_corrupt']=after;save()
        assert after['crc_failures']-before['crc_failures']==1
        svc.terminate();svc.wait(timeout=10)
        results['stopped_service_recompute']=generate(url,tokens,8)
        (consumer/'metrics.txt').write_text(get(url+'/metrics').decode());save()
    probe.close()
events=read_events(consumer/'events.jsonl');results['consumer_events']=events
assert sum(e['event']=='hit' for e in events)==1,events
assert next(e for e in events if e['event']=='hit')['blocks_checked']==64,events
assert sum(e['event']=='load_failure' for e in events)==1,events
for key in ['published','namespace_miss','hit_after_publisher_exit','corrupt_read_recompute','stopped_service_recompute']:
    assert results[key]['output_ids']==results['reference']['output_ids'],(key,results)
results['all_output_token_ids_match']=True;save()
print('real vLLM namespace miss, publisher exit, physical-file CRC GET failure and unavailable service: recompute IDs PASS')
