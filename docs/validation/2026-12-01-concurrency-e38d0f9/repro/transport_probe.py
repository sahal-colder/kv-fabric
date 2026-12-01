#!/usr/bin/env python3
import ctypes as C,hashlib,json,os,pathlib,sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'source/scripts'),str(ROOT/'source/integrations/vllm')]
from bench_vllm_kv import process,await_ready
from kvfabric_vllm.bridge import Bridge,Spec
OUT=ROOT/'raw/transport-probe';OUT.mkdir()
def counters():
    base=pathlib.Path('/sys/class/infiniband/kvfrxe0/ports/1/hw_counters')
    return {p.name:int(p.read_text()) for p in base.iterdir()}
before=counters()
cmd=[str(ROOT/'build/bin/kvf-cache-service'),'--backend','uring','--transport','rdma','--listen','192.0.2.201:0','--target',str(OUT/'cache.bin'),'--page-bytes','4096','--capacity','1048576','--depth','8']
with process(cmd,os.environ.copy(),OUT/'service.log') as svc:
    await_ready(svc,OUT/'service.log',lambda:'READY ' in (OUT/'service.log').read_text(),10)
    ready=next(x for x in (OUT/'service.log').read_text().splitlines() if x.startswith('READY '));assert 'transport=rdma' in ready
    endpoint=ready.split()[1];spec=Spec(b'127.0.0.1:1',b'wire-proof',b'wire-proof',16,1,4096)
    rdma=Bridge(str(ROOT/'build/src/integration/libkvf_vllm.so'),spec,{'endpoint':endpoint,'network':'rdma'})
    ids,hashes=rdma.chain(list(range(64)))
    expected=bytes((i*17+3)%256 for i in range(16384));src=C.create_string_buffer(expected);dst=C.create_string_buffer(16384)
    assert rdma.transfer(ids,hashes,0,4,C.addressof(src))==0
    assert rdma.lookup(hashes,0,4,2000)==4
    assert rdma.transfer(ids,hashes,0,4,C.addressof(dst),2000)==0
    assert dst.raw==expected
    stats=rdma.store.stats();rdma.close()
    tcp=Bridge(str(ROOT/'build/src/integration/libkvf_vllm.so'),spec,{'endpoint':endpoint,'network':'tcp','timeout_ms':1000})
    try:tcp.store.stats()
    except OSError as error:tcp_error=str(error)
    else:raise AssertionError('RDMA endpoint unexpectedly accepted TCP cache RPC')
    tcp.close()
after=counters();delta={k:after[k]-before[k] for k in before};assert delta['rdma_sends']>0 and delta['rdma_recvs']>0 and delta['sent_pkts']>0,delta
result=dict(service_ready=ready,selected_network='rdma',verified_payload_bytes=16384,payload_sha256=hashlib.sha256(expected).hexdigest(),rdma_put_get_lookup_pass=True,tcp_same_endpoint_error=tcp_error,service_stats=stats,rxe_before=before,rxe_after=after,rxe_delta=delta,scope='same-host RXE, IPv4 route uses lo; dedicated veth owns RXE GID; not physical cross-host traffic')
(OUT/'result.json').write_text(json.dumps(result,indent=2));print(json.dumps(result,indent=2))
