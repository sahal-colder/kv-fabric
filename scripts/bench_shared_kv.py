#!/usr/bin/python3
"""Closed-loop independent client processes against a running shared KV service.
Every sample retains rejected/missed/timed-out calls; throughput counts successes.
CPU deltas include all threads in the independent service, including its poller.
"""
import argparse
import csv
import ctypes as C
import json
import math
import multiprocessing as mp
from pathlib import Path
import random
import statistics
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'integrations/vllm'))
from kvfabric_vllm.bridge import Bridge,Spec


def bridge(options):
    return Bridge(options['library'],Spec(b'127.0.0.1:1',b'shared-service-benchmark-v1',b'bench:shared',16,1,options['bytes']),
                  {'endpoint':options['endpoint'],'timeout_ms':5000,'transport':options['transport']})


def patterns(size):return [bytes((k*17+j)%256 for j in range(4096))*(size//4096) for k in range(64)]


def client(index,options,barrier,queue):
    try:
        b=bridge(options);ids,hashes=b.chain(list(range(64*16)));data=patterns(options['bytes'])
        buffer=C.create_string_buffer(options['bytes']*options['batch']);rng=random.Random(index+options['seed'])
        rows=[];barrier.wait(timeout=60);begin=time.perf_counter_ns();cpu=time.process_time_ns()
        for i in range(options['requests']):
            write=rng.randrange(100)>=options['read_percent'];first=rng.randrange(65-options['batch'])
            if write:
                # Fresh complete-page chains force real writes rather than dedup hits.
                tokens=[1000000+options['seed']*10000+index*100000+i*options['batch']*16+j for j in range(options['batch']*16)]
                _,keys=b.chain(tokens);expected=b''.join(data[k] for k in range(options['batch']));C.memmove(buffer,expected,len(expected))
            else:keys=hashes;expected=b''.join(data[first:first+options['batch']])
            start=time.perf_counter_ns()
            status=b.store.transfer(keys,0 if write else first,options['batch'],C.addressof(buffer),None if write else 5000)
            elapsed=time.perf_counter_ns()-start
            if status==0 and not write:assert buffer.raw==expected,'shared SSD payload mismatch'
            rows.append(dict(client=index,pid=__import__('os').getpid(),iteration=i,operation='put' if write else 'get',
                bytes=len(expected),latency_ms=elapsed/1e6,status=status,verified_bytes=len(expected) if status==0 and not write else 0))
        queue.put(dict(rows=rows,start=begin,end=time.perf_counter_ns(),cpu_ms=(time.process_time_ns()-cpu)/1e6,client_io=b.store.client_stats()))
        b.close()
    except BaseException as exc:
        try:barrier.abort()
        except Exception:pass
        queue.put(dict(error=repr(exc)))


def distribution(values):
    v=sorted(values)
    return dict(n=len(v),p50=statistics.median(v),p95=v[math.ceil(len(v)*.95)-1],p99=v[math.ceil(len(v)*.99)-1],maximum=v[-1]) if v else None


def main(args):
    args.out.mkdir(parents=True,exist_ok=False)
    options=dict(endpoint=args.endpoint,library=str(args.library.resolve()),bytes=args.page_bytes,
                 clients=args.clients,requests=args.requests,batch=args.batch,read_percent=args.read_percent,seed=args.seed,transport=args.transport)
    b=bridge(options);ids,hashes=b.chain(list(range(64*16)));data=patterns(args.page_bytes)
    for first in range(0,64,4):
        value=C.create_string_buffer(b''.join(data[first:first+4]));assert b.transfer(ids,hashes,first,4,C.addressof(value))==0
    context=mp.get_context('spawn');barrier=context.Barrier(args.clients+1);queue=context.Queue()
    children=[context.Process(target=client,args=(i,options,barrier,queue)) for i in range(args.clients)]
    for child in children:child.start()
    # Main waits until each child has allocated its buffers and loaded the library.
    while barrier.n_waiting<args.clients:
        if any(not p.is_alive() for p in children):raise RuntimeError('client failed during setup')
        time.sleep(.005)
    before=b.store.stats();barrier.wait(timeout=60)
    results=[queue.get(timeout=120) for _ in children]
    after=b.store.stats()
    for child in children:child.join(10);assert child.exitcode==0
    assert all('error' not in r for r in results),results
    assert before['boot']==after['boot']
    rows=[row for result in results for row in result['rows']]
    with (args.out/'samples.csv').open('w') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    seconds=(max(r['end'] for r in results)-min(r['start'] for r in results))/1e9
    good=[r for r in rows if r['status']==0];cpu=after['cpu_ms']-before['cpu_ms']
    summary=dict(options=options,backend=after['backend'],service_before=before,service_after=after,
        wall_s=seconds,successful_ops=len(good),attempted_ops=len(rows),ops_s=len(good)/seconds,
        mib_s=sum(r['bytes'] for r in good)/(1048576*seconds),server_cpu_ms=cpu,
        client_io=[r['client_io'] for r in results],
        client_cpu_ms=sum(r['cpu_ms'] for r in results),
        server_cpu_window_ms=after['uptime_ms']-before['uptime_ms'],
        server_average_cores=cpu/(after['uptime_ms']-before['uptime_ms']),
        successful_ops_per_server_cpu_second=len(good)/(cpu/1000),
        statuses={str(status):sum(r['status']==status for r in rows) for status in sorted({r['status'] for r in rows})},
        read_latency_ms=distribution([r['latency_ms'] for r in rows if r['operation']=='get']),
        write_latency_ms=distribution([r['latency_ms'] for r in rows if r['operation']=='put']),
        verified_bytes=sum(r['verified_bytes'] for r in rows),
        cpu_scope='full service process delta around the barrier/result-collection window; all I/O/polling threads included')
    (args.out/'result.json').write_text(json.dumps(summary,indent=2)+'\n');print(json.dumps(summary),flush=True);b.close()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--endpoint',required=True)
    p.add_argument('--library',type=Path,default=ROOT/'build-restart/src/integration/libkvf_vllm.so')
    p.add_argument('--out',type=Path,required=True);p.add_argument('--page-bytes',type=int,default=589824)
    p.add_argument('--clients',type=int,choices=[1,4,8,16,32],default=4)
    p.add_argument('--requests',type=int,default=100);p.add_argument('--batch',type=int,choices=[1,4,8],default=1)
    p.add_argument('--read-percent',type=int,choices=[90,100],default=100)
    p.add_argument('--transport',choices=['oneshot','connection','buffers','reuse'],default='reuse')
    p.add_argument('--seed',type=int,default=123)
    args=p.parse_args();assert args.requests>0 and 0<args.page_bytes<=1048576 and args.page_bytes%4096==0
    main(args)
