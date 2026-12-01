#!/usr/bin/env python3
import argparse, contextlib, json, os, pathlib, sys, types
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source/tests/nanovllm'))
sys.path.insert(0,str(ROOT/'source/integrations/vllm'))
import test_remote_inference as remote
import test_shared_inference as shared
from kvfabric_vllm.bridge import Bridge,Spec
p=argparse.ArgumentParser();p.add_argument('--device',default='cpu');a=p.parse_args()
OUT=ROOT/'raw'/('nano-'+a.device);OUT.mkdir()
events=OUT/'transcript.jsonl'
def record(**row):
    with events.open('a') as f:f.write(json.dumps(row)+'\n')
Original=remote.Child
class Recorded(Original):
    def __init__(self,*args,**kw):
        super().__init__(*args,**kw)
        record(event='start',pid=self.process.pid,command=self.process.args)
    def receive(self):
        line=super().receive();record(event='stdout',pid=self.process.pid,line=line)
        return line
    def send(self,line):
        record(event='stdin',pid=self.process.pid,line=line);return super().send(line)
    def close(self,*args,**kw):
        if self.errors.closed:return
        saved=os.dup(self.errors.fileno())
        try:super().close(*args,**kw)
        finally:
            with os.fdopen(saved,'r') as f:
                f.seek(0);record(event='exit',pid=self.process.pid,code=self.process.returncode,stderr=f.read())
remote.Child=shared.Child=Recorded
args=types.SimpleNamespace(service=ROOT/'build/bin/kvf-cache-service',worker=ROOT/'build/bin/test_nano_remote_worker',device=a.device,transport='rdma',listen='192.0.2.201:0')
work=OUT/'original';work.mkdir();shared.run(args,work)
work=OUT/'corruption';work.mkdir();files=remote.fixtures(work)
env=dict(os.environ,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',NV_TEST_KV_TRANSPORT='rdma')
def worker(mode,endpoint='-'):
    return Recorded([args.worker,*files,a.device,mode,endpoint,'crc-fallback',4,48,2000,8],env=env)
with worker('cold') as baseline:cold=baseline.infer(remote.TARGET,command='inspect')
with shared.service(args.service,work,env,listen=args.listen,transport=args.transport) as service:
    endpoint=service.endpoint.split()[0]
    b=Bridge(str(ROOT/'build/src/integration/libkvf_vllm.so'),Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':endpoint,'network':'rdma'})
    with worker('remote',endpoint) as publisher:published=publisher.infer(remote.SOURCE,command='inspect')
    assert publisher.process.returncode==0
    before=b.store.stats()
    path=work/'cache.bin'
    with path.open('r+b',buffering=0) as f:
        for offset in range(0,path.stat().st_size,8192):
            f.seek(offset);header=f.read(4096)
            if header[:7]==b'MIFSSD3':
                f.seek(offset+4096);value=f.read(1)
                f.seek(offset+4096);f.write(bytes([value[0]^1]));os.fsync(f.fileno());break
        else:raise AssertionError('No real MIFSSD3 record found')
    with worker('remote',endpoint) as consumer:result=consumer.infer(remote.TARGET,command='inspect')
    remote.match(result,cold,skip=0)
    assert result['remote_lookup_hits']==1 and result['remote_hit_pages']==0 and result['remote_prefetch_failures']==1,result
    assert result['kv_page_hashes']==cold['kv_page_hashes'],result
    after=b.store.stats();assert after['crc_failures']-before['crc_failures']==1
    (OUT/'corruption.json').write_text(json.dumps(dict(cold=cold,published=published,result=result,service_before=before,service_after=after,corrupted_file=str(path),corrupted_payload_offset=offset+4096),indent=2))
    b.close()
print('original shared test plus post-LOOKUP real-record CRC fallback: PASS',a.device)
