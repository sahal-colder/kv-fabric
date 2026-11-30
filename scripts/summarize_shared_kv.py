#!/usr/bin/python3
"""Summarize complete native runs without dropping errors or slow samples."""
import argparse
import csv
import json
import statistics
from pathlib import Path


def median(values):return statistics.median(values)


def main(root):
    run=json.loads((root/'run.json').read_text());assert not run.get('error'),run.get('error')
    assert all(r['matches_original'] for r in run['checks']['after'])
    groups={};round_rows=[];overload={}
    for entry in run['commands']:
        name=entry['name'];file=root/name/'result.json'
        if not file.exists() or name.startswith(('server','model','concurrent')):continue
        data=json.loads(file.read_text());o=data['options'];before=data['service_before'];after=data['service_after']
        window=after['uptime_ms']-before['uptime_ms']
        row=dict(sample=name,backend=data['backend'],page_bytes=o['bytes'],clients=o['clients'],
            read_percent=o['read_percent'],requests_per_client=o['requests'],batch=o['batch'],
            attempted_ops=data['attempted_ops'],successful_ops=data['successful_ops'],ops_s=data['ops_s'],
            mib_s=data['mib_s'],read_p50_ms=data['read_latency_ms']['p50'],read_p99_ms=data['read_latency_ms']['p99'],
            server_cpu_ms=data['server_cpu_ms'],server_cpu_window_ms=window,
            server_average_cores=data['server_cpu_ms']/window,
            cpu_us_per_success=data['server_cpu_ms']*1000/data['successful_ops'],
            client_cpu_ms=data['client_cpu_ms'],statuses=json.dumps(data['statuses'],sort_keys=True),
            verified_bytes=data['verified_bytes'],queued_highwater_is_not_recorded=True,
            active_highwater=after['max_active'],queue_capacity=after['queue_capacity'],
            evictions=after['evictions']-before['evictions'],
            quota_rejections=after['quota_rejected']-before['quota_rejected'])
        if name.startswith('overload'):
            overload[data['backend']]=row;continue
        round_rows.append(row);key=(data['backend'],o['bytes'],o['clients'],o['read_percent'])
        groups.setdefault(key,[]).append(row)
    summaries=[]
    for (backend,size,clients,read),rows in sorted(groups.items()):
        summary=dict(backend=backend,page_bytes=size,clients=clients,read_percent=read,independent_runs=len(rows),
            attempted_ops=sum(r['attempted_ops'] for r in rows),successful_ops=sum(r['successful_ops'] for r in rows))
        for field in ['ops_s','mib_s','read_p50_ms','read_p99_ms','server_cpu_ms','server_average_cores','cpu_us_per_success']:
            summary[field+'_median']=median([r[field] for r in rows])
        summary['failed_ops']=summary['attempted_ops']-summary['successful_ops']
        summaries.append(summary)
    comparisons=[]
    for row in summaries:
        if row['backend']!='spdk':continue
        other=next(r for r in summaries if r['backend']=='uring' and all(r[k]==row[k] for k in ['page_bytes','clients','read_percent']))
        comparisons.append(dict(page_bytes=row['page_bytes'],clients=row['clients'],read_percent=row['read_percent'],
            throughput_gain_percent=100*(row['ops_s_median']/other['ops_s_median']-1),
            read_p99_saved_ms=other['read_p99_ms_median']-row['read_p99_ms_median'],
            read_p99_saved_percent=100*(1-row['read_p99_ms_median']/other['read_p99_ms_median']),
            cpu_per_success_extra_percent=100*(row['cpu_us_per_success_median']/other['cpu_us_per_success_median']-1)))
    def csv_file(path,rows):
        if not rows:return
        with path.open('w') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    csv_file(root/'rounds.csv',round_rows);csv_file(root/'results.csv',summaries)
    (root/'summary.json').write_text(json.dumps(dict(results=summaries,comparisons=comparisons,overload=overload,
        scope='Throughput and per-run P99 medians across all independent runs. CPU uses its actual service clock snapshot window. All rejected/failed requests retained; overload P99 includes rejections and is not a successful-read SLO.'),indent=2)+'\n')
    print('summarized',len(round_rows),'rounds into',len(summaries),'groups')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('directory',type=Path);main(p.parse_args().directory)
