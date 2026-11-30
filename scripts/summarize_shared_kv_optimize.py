#!/usr/bin/python3
"""Summarize complete independently restarted service runs without dropping errors.
Latency/CPU ratios are first computed per run, then reduced by median; profiler
runs and the retained failed ceiling attempt are separate from formal results.
"""
import argparse
import csv
import json
from pathlib import Path
import re
import statistics as st

def write_csv(path,rows):
    if not rows:return
    with path.open('w') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)

def main(root):
    rows=[];profiles=[];states={}
    for phase in ['baseline','event','threaded','event-final','threaded-final']:
        folder=root/phase
        if not folder.exists():continue
        run=json.loads((folder/'run.json').read_text());assert run.get('finished') and not run.get('error'),phase
        assert all(c['matches_original'] for c in run['checks']['after']) and len(run['checks']['after'])==3
        assert run['final_state']['driver']=='vfio-pci' and all(e['returncode']==0 for e in run['service_exits'])
        states[phase]=dict(restored=True,service_exits=len(run['service_exits']))
        phase_rows=[]
        for p in sorted(folder.glob('*/result.json')):
            j=json.loads(p.read_text());o=j['options'];b=j['service_before'];a=j['service_after'];good=j['successful_ops'];count=j['attempted_ops']
            assert good>0 and a['boot']==b['boot'] and j['verified_bytes']>0
            row=dict(phase=phase,round=p.parent.name.split('-')[0],backend=j['backend'],page_bytes=o['bytes'],clients=o['clients'],read_percent=o['read_percent'],transport=o.get('transport','oneshot'),completion=run['args']['completion'],attempted_ops=count,successful_ops=good,failed_ops=count-good,ops_s=j['ops_s'],mib_s=j['mib_s'],p50_ms=j['read_latency_ms']['p50'],p99_ms=j['read_latency_ms']['p99'],cpu_us_per_op=j['server_cpu_ms']*1000/good,average_cores=j['server_average_cores'],client_cpu_us_per_op=j['client_cpu_ms']*1000/good)
            for name in ['queue_ns','io_ns','crc_ns','host_copy_ns','receive_ns','send_ns']:
                row[name.removesuffix('_ns')+'_us_per_call']=(a[name]-b[name])/count/1000 if name in a and name in b else None
            client=j.get('client_io')
            for field in ['connections','allocations','retries','connect_ns','allocation_ns','encode_ns','rpc_ns','crc_ns','copy_ns','pool_ns']:
                row['client_'+field+'_per_call']=sum(c[field] for c in client)/count if client and all(client) else None
            if p.parent.name.startswith('profile-'):profiles.append(row)
            else:phase_rows.append(row)
        args=run['args'];expected=args['rounds']*2*len(args['sizes'])*len(args['clients'])*len(args['reads'])*len(args['transports'])
        assert len(phase_rows)==expected,(phase,len(phase_rows),expected)
        rows+=phase_rows
    keys=['phase','backend','page_bytes','clients','read_percent','transport','completion'];groups={}
    for row in rows:groups.setdefault(tuple(row[k] for k in keys),[]).append(row)
    results=[]
    for values,members in sorted(groups.items()):
        d=dict(zip(keys,values));d.update(independent_runs=len(members),attempted_ops=sum(r['attempted_ops'] for r in members),failed_ops=sum(r['failed_ops'] for r in members))
        for field in ['ops_s','mib_s','p50_ms','p99_ms','cpu_us_per_op','average_cores','client_cpu_us_per_op']:
            d[field+'_median']=st.median(r[field] for r in members)
        results.append(d)
    native=[];nfolder=root/'native-ceiling-final'
    if nfolder.exists():
        run=json.loads((nfolder/'run.json').read_text());assert run.get('finished') and not run.get('error')
        assert len(run['checks']['after'])==3 and all(r['matches_original'] for r in run['checks']['after'])
        for p in sorted(nfolder.glob('r*-*.json')):
            j=json.loads(p.read_text());assert sum(j['latency_histogram_us'])==j['operations'] and j['max_inflight']==j['qd']
            native.append(dict(round=p.stem.split('-')[0],backend=j['backend'],bytes=j['bytes'],qd=j['qd'],operations=j['operations'],mib_s=j['mib_s'],cpu_seconds=j['cpu_seconds'],seconds=j['seconds'],p99_us_bucket=j['p99_us_bucket'],max_inflight=j['max_inflight'],verified_final_dma_bytes=j['verified_final_dma_bytes']))
        assert len(native)==run['args']['rounds']*2*len(run['args']['sizes'])*len(run['args']['depths'])
        states['native-ceiling-final']=dict(restored=True)
    write_csv(root/'rounds.csv',rows);write_csv(root/'results.csv',results);write_csv(root/'profile-runs.csv',profiles);write_csv(root/'native-ceiling-rounds.csv',native)
    data=dict(results=results,ordinary_attempted_ops=sum(r['attempted_ops'] for r in rows),ordinary_failed_ops=sum(r['failed_ops'] for r in rows),rounds=len(rows),states=states,scope='Medians of per-run values. Profile samples are excluded; cumulative overlapping stage times are not additive. Native ceiling excludes application CRC/copies and verifies retained DMA buffers only after drain. Histogram last bucket means >=10000 us; it is not an exact tail estimate.')
    (root/'summary.json').write_text(json.dumps(data,indent=2)+'\n');print(json.dumps({k:v for k,v in data.items() if k!='results'},indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);main(p.parse_args().root)
