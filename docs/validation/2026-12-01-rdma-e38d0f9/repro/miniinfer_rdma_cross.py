#!/usr/bin/env python3
import json, os, pathlib, re, subprocess, sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'source/tests/nanovllm'),str(ROOT/'source/scripts'),str(ROOT/'source/integrations/vllm')]
from test_remote_inference import fixtures,SOURCE,TARGET
from bench_vllm_kv import process,await_ready
from kvfabric_vllm.bridge import Bridge,Spec
OUT=ROOT/'raw/miniinfer-cross';OUT.mkdir();files=fixtures(OUT)
env=dict(os.environ,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
rows=[]
def run(name,binary,prompt,endpoint=None,tenant='cross',cold=False):
    cmd=[str(ROOT/'build/bin'/binary),str(files[0]),'-z',str(files[1]),'-i',prompt,'-n','8','-t','0','-s','1234','--ids','--ignore-eos','--trace','--blocks','48','--block-size','4','--device','cpu']
    if endpoint:cmd+=['--remote-kv','--kv-cache-endpoint',endpoint,'--kv-page-size','4','--kv-tenant',tenant,'--kv-transport','rdma']
    if cold:cmd+=['--no-cache']
    p=subprocess.run(cmd,env=env,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
    (OUT/(name+'.stdout')).write_text(p.stdout);(OUT/(name+'.stderr')).write_text(p.stderr)
    row=dict(name=name,pid=None,command=cmd,exit_code=p.returncode,stdout=p.stdout,stderr=p.stderr)
    rows.append(row)
    (OUT/'results.json').write_text(json.dumps(rows,indent=2))
    assert p.returncode==0,row
    row['output_ids']=list(map(int,re.search(r'^\[0\] (.*)$',p.stdout,re.M).group(1).split()))
    row['metrics']={k:int(v) for k,v in re.findall(r'(prefilled|remote_prefill_skipped_tokens|remote_prefetch_failures|remote_published_pages|remote_import_bytes|remote_lookup_hits)=(\d+)',p.stderr)}
    if endpoint:assert 'active_transport=RDMA_RSOCKET' in p.stderr,row
    return row
cold=run('cold-miniinfer','miniinfer',TARGET,cold=True)
assert cold['metrics']['prefilled']==32
for backend in ['uring','spdk']:
    folder=OUT/backend;folder.mkdir();target=folder/'cache.bin';capacity=1048576
    if backend=='spdk':
        with target.open('xb') as f:f.truncate(capacity)
        cfg=folder/'spdk.json';cfg.write_text(json.dumps({'subsystems':[{'subsystem':'iobuf','config':[{'method':'iobuf_set_options','params':{'small_pool_count':1024,'large_pool_count':64}}]},{'subsystem':'bdev','config':[{'method':'bdev_set_options','params':{'bdev_io_pool_size':256,'bdev_io_cache_size':32}},{'method':'bdev_aio_create','params':{'name':'CrossAio','filename':str(target),'block_size':4096}}]}]}));target=cfg
    cmd=[str(ROOT/'build/bin/kvf-cache-service'),'--backend',backend,'--target',str(target),'--transport','rdma','--listen','192.0.2.201:0','--page-bytes','4096','--capacity',str(capacity),'--depth','8','--bdev','CrossAio','--reactor-mask','0x1','--no-huge']
    log=folder/'service.log'
    with process(cmd,env,log) as svc:
        await_ready(svc,log,lambda:'READY ' in log.read_text(),10)
        endpoint=next(l for l in log.read_text().splitlines() if l.startswith('READY ')).split()[1]
        probe=Bridge(str(ROOT/'build/src/integration/libkvf_vllm.so'),Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':endpoint,'network':'rdma'})
        for pub,con in [('nanovllm','miniinfer'),('miniinfer','nanovllm')]:
            name=f'{backend}-{pub}-to-{con}';before=probe.store.stats()
            published=run(name+'-publisher',pub,SOURCE,endpoint,tenant=name)
            assert published['metrics']['remote_published_pages']==5
            result=run(name+'-consumer',con,TARGET,endpoint,tenant=name)
            assert result['output_ids']==cold['output_ids'],result
            assert result['metrics']['remote_prefill_skipped_tokens']==20 and result['metrics']['prefilled']==12,result
            after=probe.store.stats();assert after['read_pages']-before['read_pages']==5
            (folder/(name+'-service-stats.json')).write_text(json.dumps(dict(before=before,after=after),indent=2))
        miss=run(backend+'-namespace-miss','miniinfer',TARGET,endpoint,tenant='absent')
        assert miss['output_ids']==cold['output_ids'] and miss['metrics']['remote_prefill_skipped_tokens']==0 and miss['metrics']['prefilled']==32
        probe.close()
    fallback=run(backend+'-stopped-service','miniinfer',TARGET,endpoint)
    assert fallback['output_ids']==cold['output_ids'] and fallback['metrics']['remote_prefetch_failures']==1 and fallback['metrics']['prefilled']==32
(OUT/'results.json').write_text(json.dumps(rows,indent=2))
print('Nano-VLLM <-> MiniInfer independent CLI processes; publisher exit, both backends, namespace miss and stopped-service recompute: PASS')
