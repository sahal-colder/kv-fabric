"""Paired production connector loads; data-only test, not model inference."""
import sys,os,time,json,random,ctypes
from pathlib import Path
import numpy as np
import torch
import argparse
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--build',type=Path,required=True)
p.add_argument('--out',type=Path,required=True)
p.add_argument('--tier',choices=['cpu','disk'],default='cpu')
p.add_argument('--depths',type=int,nargs='+',default=[4])
p.add_argument('--samples',type=int,default=30)
p.add_argument('--warmup',type=int,default=5)
a=p.parse_args()
if a.samples<1 or a.warmup<0 or any(d<1 or d>64 for d in a.depths):p.error('invalid sample count, warmup or I/O depth')
SRC=Path(__file__).resolve().parents[2];B=a.build.resolve()
sys.path[:0]=[str(SRC/'scripts'),str(SRC/'integrations/vllm')]
from bench_vllm_kv import directory
from kvfabric_vllm.bridge import Bridge,Spec
from kvfabric_vllm.cuda_pages import CudaPages
from kvfabric_vllm.connector import KVFabricConnector,Transfer
torch.set_num_threads(2)
OUT=a.out.resolve();OUT.mkdir(parents=True,exist_ok=False)
PAGES=512;LAYERS=36;SHAPE=(2,16,2,128);PAGE_BYTES=589824
source=torch.empty((PAGES,LAYERS,*SHAPE),dtype=torch.bfloat16)
raw=source.view(torch.uint8).numpy().reshape(PAGES,LAYERS,16384)
pattern=np.arange(16384,dtype=np.uint16)
for p in range(PAGES):
 for l in range(LAYERS):raw[p,l]=((pattern*17)^(pattern>>8)^p^(p>>8)*73^l*11).astype(np.uint8)
blocks=list(range(640));random.Random(673).shuffle(blocks);blocks=blocks[:PAGES]
tensors=[torch.empty((640,*SHAPE),dtype=torch.bfloat16,device='cuda') for _ in range(LAYERS)]
all_rows=[]
with directory(B/'bin/kvfabricd',OUT/'directory.log',4096) as ctl:
 for depth in a.depths:
  tier=a.tier
  folder=OUT/(tier+'-'+str(depth));folder.mkdir();spec=Spec(ctl.encode(),b'load-path-test',(tier+str(depth)).encode(),16,LAYERS,16384)
  bridge=Bridge(str(B/'src/integration/libkvf_vllm.so'),spec)
  path=folder/'private-kv.bin'
  try:
   mode=bridge.open('audit-'+tier,os.fsencode(path) if tier=='disk' else None,1024,depth)
   assert mode==('cpu' if tier=='cpu' else 'direct-uring-fixed'),mode
   tokens=[100+i%20000 for i in range(PAGES*16)];ids,hashes=bridge.chain(tokens)
   for first in range(0,PAGES,bridge.window):
    count=min(bridge.window,PAGES-first)
    assert bridge.transfer(ids,hashes,first,count,source.data_ptr()+first*PAGE_BYTES)==0
   assert bridge.lookup(hashes,0,PAGES,30000)==PAGES
   obj=KVFabricConnector.__new__(KVFabricConnector)
   obj._bridge=bridge;obj._cuda=CudaPages(bridge.lib,tensors,SHAPE,128)
   obj._read_slots=[obj._cuda.slot(),obj._cuda.slot()];obj._read_slot=obj._read_slots[0]
   obj._rdma_pipeline=False;obj._direct_receive=False;obj._load_ms=30000;obj._device=torch.device('cuda:0')
   obj._load_stream=torch.cuda.Stream();obj._verify=False;obj._record=lambda *a,**kw:None
   item=Transfer('audit',tokens,0,blocks)
   # Source and destination coexist in one worker; no remote fallback is expected.
   def verify():
    with torch.cuda.stream(obj._load_stream):
     for first in range(0,PAGES,128):
      count=min(128,PAGES-first);slot=obj._read_slots[0]
      obj._cuda.launch(slot,blocks[first:first+count],obj._load_stream,gather=True)
      slot[0][:count].copy_(slot[1][:count],non_blocking=True);obj._load_stream.synchronize()
      assert torch.equal(slot[0][:count].view(torch.uint8),source[first:first+count].view(torch.uint8))
   for round in range(-a.warmup,a.samples):
    for pos,pipeline in enumerate(([False,True] if round%2==0 else [True,False]),1):
     obj._cuda_load_pipeline=pipeline
     cpu=time.process_time_ns();begin=time.perf_counter_ns();result=obj._load_impl(item)
     wall=time.perf_counter_ns()-begin;cpu=time.process_time_ns()-cpu
     assert result==(None,0),result
     verify()
     if round>=0:
      x=dict(tier=tier,depth=depth,io_mode=mode,round=round+1,position=pos,pipeline=pipeline,payload_bytes=PAGES*PAGE_BYTES,wall_ns=wall,cpu_ns=cpu,verified_bytes=PAGES*PAGE_BYTES)
      all_rows.append(x);(OUT/'samples.json').write_text(json.dumps(all_rows,indent=2))
      print('RESULT',tier,round+1,pipeline,wall/1e6,'ms',flush=True)
  finally:
   bridge.close();path.unlink(missing_ok=True)
print('FINISHED',len(all_rows),'loads fully byte verified',flush=True)
