#!/usr/bin/python3
"""Actual Qwen producer/consumers share one live storage service; no snapshot files.
One 8-GiB GPU time-multiplexes independent full Worker process trees. Concurrent
non-GPU clients are tested separately; this is not a multi-GPU scaling claim.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes as C
import json
import os
from pathlib import Path
import shutil
import socket
import socketserver
import struct
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'integrations/vllm')]
from bench_vllm_kv import (generate,get,kvfabric_config,server,token_sources,read_events,wait_kvf_idle)
from kvfabric_vllm.bridge import Bridge,Spec


def write(path,value):path.write_text(json.dumps(value,indent=2)+'\n')

def exact(sock,size):
    data=b''
    while len(data)<size:
        part=sock.recv(size-len(data))
        if not part:raise EOFError()
        data+=part
    return data


@contextmanager
def drop_get_proxy(endpoint):
    host,port=endpoint.rsplit(':',1)
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                header=exact(self.request,36);body=exact(self.request,struct.unpack('!I',header[24:28])[0])
                if struct.unpack('!H',header[8:10])[0]==66:
                    self.server.dropped+=1
                    return
                with socket.create_connection((host,int(port)),timeout=3) as remote:
                    remote.sendall(header+body);reply=exact(remote,36)
                    data=exact(remote,struct.unpack('!I',reply[24:28])[0]);self.request.sendall(reply+data)
            except (OSError,EOFError):return
    class Proxy(socketserver.ThreadingTCPServer):
        allow_reuse_address=True
        daemon_threads=True
    with Proxy(('127.0.0.1',0),Handler) as proxy:
        proxy.dropped=0;thread=threading.Thread(target=proxy.serve_forever);thread.start()
        try:yield f'127.0.0.1:{proxy.server_address[1]}',proxy
        finally:proxy.shutdown();thread.join()


def main(args):
    out=args.out.resolve();out.mkdir(parents=True,exist_ok=False)
    for name in ['hot.json','requests.json','workload.json']:shutil.copy2(args.workload/name,out/name)
    workload=json.loads((out/'workload.json').read_text());requests=json.loads((out/'requests.json').read_text())
    lib=str(args.build.resolve()/'src/integration/libkvf_vllm.so')
    # Namespace unused by STATS. This object owns no local cache or device.
    probe=Bridge(lib,Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':args.endpoint})
    initial=probe.store.stats();results={};reference=None
    def run(name,endpoint=None,publish=False,expect_failure=False):
        nonlocal reference
        folder=out/name;folder.mkdir();metrics=folder/'events.jsonl'
        options=['--no-enable-prefix-caching']
        if endpoint:
            options+=kvfabric_config(dict(library=lib,checkpoint_id=workload['checkpoint_id'],
                shared_store=dict(endpoint=endpoint,timeout_ms=1000),cuda_batch=True,
                lookup_timeout_ms=1000,load_timeout_ms=5000,save_prefix_tokens=1024,
                disable_save=not publish,metrics_file=str(metrics)))
        before=probe.store.stats()
        env=dict(VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2')
        with server(args.model,folder/'vllm.log',1040,256*1024*1024,3,options,env) as url:
            if publish:
                rows=[]
                for request in requests:
                    rows.append(generate(url,request['tokens'],8));wait_kvf_idle(metrics)
            else:
                with ThreadPoolExecutor(max_workers=3) as clients:
                    rows=list(clients.map(lambda r:generate(url,r['tokens'],8),requests))
            for _ in range(30):
                text=get(url+'/metrics').decode();sources=token_sources(text)
                if sum(sources.values())==3075:break
                time.sleep(.1)
            (folder/'metrics.txt').write_text(text)
            if publish:wait_kvf_idle(metrics)
        events=read_events(metrics)
        ids=[r['output_ids'] for r in rows]
        if reference is None:reference=ids
        assert ids==reference,(name,'output Token ID mismatch')
        after=probe.store.stats();assert after['boot']==initial['boot'],'storage service restarted'
        if name.startswith('consumer'):
            assert sources.get('external_kv_transfer')==3072,sources
            assert sources.get('local_compute')==3,sources
            assert before['written_pages']==after['written_pages'],'read-only consumer published data'
        if expect_failure:
            assert any(e['event']=='load_failure' for e in events),'expected transfer failure'
            assert sources.get('external_kv_transfer',0)==0,sources
            assert sources.get('local_compute')==3075,sources
        if name=='producer':assert after['written_pages']==96,after
        value=dict(requests=rows,token_sources=sources,outputs_match=True,service_before=before,service_after=after,
            hits=[e for e in events if e['event']=='hit'],failures=[e for e in events if e['event'].endswith('failure')])
        write(folder/'result.json',value);results[name]=value;print(name+': PASS',flush=True)
    run('recompute')
    run('producer',args.endpoint,publish=True)
    run('consumer-1',args.endpoint)
    with drop_get_proxy(args.endpoint) as (endpoint,proxy):
        run('transfer-failure',endpoint,expect_failure=True)
        assert proxy.dropped>=3
    run('consumer-2',args.endpoint)
    write(out/'validation.json',dict(service_boot=initial['boot'],same_service_survived_all_workers=True,
        producer_unique_pages=96,consumer_external_tokens=3072,consumer_count=2,
        failed_get_recomputed=True,all_output_ids_match=True,scope='independent GPU Workers are time-multiplexed; each consumer submits 3 concurrent requests'))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--endpoint',required=True)
    p.add_argument('--out',type=Path,required=True);p.add_argument('--model',required=True)
    p.add_argument('--workload',type=Path,required=True);p.add_argument('--build',type=Path,default=ROOT/'build-restart')
    main(p.parse_args())
