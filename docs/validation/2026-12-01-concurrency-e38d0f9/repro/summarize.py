#!/usr/bin/env python3
import collections,csv,datetime,json,math,pathlib,subprocess
ROOT=pathlib.Path(__file__).resolve().parents[1]
def dump(p,v):p.write_text(json.dumps(v,indent=2)+'\n')
def write_csv(path,rows):
    fields=list(dict.fromkeys(k for r in rows for k in r))
    with path.open('w') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows({k:json.dumps(v,separators=(',',':')) if isinstance(v,(dict,list)) else v for k,v in r.items()} for r in rows)
def main():
    rows=[];summary=[];boots=[]
    for config in ['rdma-uring','tcp-spdk','rdma-spdk','tcp-uring']:
        folder=ROOT/'raw'/('sweep-'+config)
        with (folder/'requests.csv').open() as f:rows.extend(csv.DictReader(f))
        for item in json.loads((folder/'summary.json').read_text()):
            r=dict(item);n=r['n'];mode=r['mode']
            cells=[json.loads(p.read_text()) for p in folder.glob(f'round*-{mode}/c{r["concurrency"]}/result.json')];assert len(cells)==2
            boots.extend(x['service_before']['boot'] for x in cells)
            r['cache_evictions']=sum(x['cache_evictions'] for x in cells)
            for field in ['crc_failures','io_failures','rejected','quota_rejected']:
                r['service_'+field]=sum(x['service_after'][field]-x['service_before'][field] for x in cells)
                assert r['service_'+field]==0,(config,mode,field)
            r['ttft_p50_ms']=r['ttft_ms']['p50'];r['ttft_p95_ms']=r['ttft_ms']['p95'];r['ttft_p99_ms']=r['ttft_ms']['p99'];r['e2e_p95_ms']=r['e2e_ms']['p95']
            r['local_compute_tokens']=r['sources'].get('local_compute',0);r['local_cache_hit_tokens']=r['sources'].get('local_cache_hit',0);r['external_hit_tokens']=r['sources'].get('external_kv_transfer',0)
            r['target_hit_tokens']=n*256 if mode!='full' else 0
            r['expected_hit_source_verified']=(r['local_compute_tokens']==n*(513 if mode=='full' else 257) and r['local_cache_hit_tokens']==(n*256 if mode=='local' else 0) and r['external_hit_tokens']==(n*256 if mode=='shared' else 0))
            subset=[x for x in rows if x['backend']==r['backend'] and x['network']==r['network'] and x['mode']==mode and int(x['concurrency'])==r['concurrency']]
            r['requests_with_save_skipped']=sum(int(x['save_skipped_events'])>0 for x in subset)
            r['requests_with_load_failure']=sum(int(x['load_failures'])>0 for x in subset)
            r['requests_with_partial_publication']=sum(0<int(x['published_tokens'])<256 for x in subset) if mode=='shared' else 0
            if mode=='shared':
                assert sum(int(x['published_tokens']) for x in subset)/16*589824==r['written_payload_bytes']
                assert sum(int(x['shared_hit_tokens']) for x in subset)/16*589824==r['read_payload_bytes']
            r['read_mib_per_request']=r['read_payload_bytes']/1048576/n;r['written_mib_per_request']=r['written_payload_bytes']/1048576/n
            r['read_payload_mib_s']=r['read_mib_per_request']*r['req_s'];r['written_payload_mib_s']=r['written_mib_per_request']*r['req_s']
            target=(n*512-r['external_hit_tokens'])/16*589824 if mode=='shared' else 0
            r['target_new_write_payload_bytes']=target;r['new_write_coverage']=r['written_payload_bytes']/target if target else None
            summary.append(r)
    assert len(rows)==13056,len(rows)
    assert len(boots)==len(set(boots))==120
    assert all(r['expected_hit_source_verified'] for r in summary)
    assert all(r['http_failures']==r['load_failures']==r['save_failures']==r['preemptions']==0 for r in summary)
    assert all(r['read_payload_bytes']==r['n']*16*589824 if r['mode']=='shared' else r['read_payload_bytes']==r['written_payload_bytes']==0 for r in summary)
    counts=collections.Counter((r['backend'],r['network'],r['mode'],int(r['concurrency'])) for r in rows)
    assert len(counts)==60 and all(n==(64 if key[3]==1 else 256) for key,n in counts.items()),counts
    references={};multiplicity=collections.Counter()
    for row in rows:
        key=row['prompt_sha256'];output=json.loads(row['output_ids'])
        if key in references:assert references[key]==output,row
        else:references[key]=output
        multiplicity[key]+=1
        assert row['status']=='ok' and row['token_ids_match']=='True',row
    assert len(references)==256
    assert collections.Counter(multiplicity.values())=={60:64,48:192}
    recommendations=[]
    for backend in ['uring','spdk']:
        for network in ['tcp','rdma']:
            values=[r for r in summary if r['backend']==backend and r['network']==network and r['mode']=='shared']
            eligible=[r for r in values if r['http_failures']==r['load_failures']==r['save_failures']==0 and r['expected_hit_source_verified']]
            best=max(eligible,key=lambda r:r['req_s']);knee=min((r for r in eligible if r['req_s']>=.95*best['req_s']),key=lambda r:r['concurrency'])
            faithful=[r for r in eligible if r['requests_with_save_skipped']==0 and r['new_write_coverage']>=.999]
            complete=max(faithful,key=lambda r:r['req_s']) if faithful else None
            recommendations.append(dict(backend=backend,network=network,peak_tested_concurrency=best['concurrency'],peak_req_s=best['req_s'],peak_ttft_p95_ms=best['ttft_p95_ms'],peak_new_write_coverage=best['new_write_coverage'],knee_95pct_concurrency=knee['concurrency'],knee_req_s=knee['req_s'],knee_ttft_p95_ms=knee['ttft_p95_ms'],knee_new_write_coverage=knee['new_write_coverage'],complete_write_concurrency=complete['concurrency'] if complete else None,complete_write_req_s=complete['req_s'] if complete else None,complete_write_ttft_p95_ms=complete['ttft_p95_ms'] if complete else None,criterion='shared-hit rows; fastest tested throughput, smallest concurrency >=95% peak, and fastest zero-skip >=99.9% new-write-coverage point separately'))
    write_csv(ROOT/'raw/all-requests.csv',rows);write_csv(ROOT/'raw/performance-summary.csv',summary);write_csv(ROOT/'raw/recommendations.csv',recommendations)
    dump(ROOT/'raw/performance-summary.json',summary);dump(ROOT/'raw/recommendations.json',recommendations)
    smoke_count=sum(sum(1 for _ in csv.DictReader(p.open())) for p in (ROOT/'raw').glob('smoke-*/requests.csv'))
    integrity=dict(formal_requests=len(rows),formal_cells=len(counts),unique_prompts=len(references),all_output_token_ids_match=True,smoke_requests_excluded=smoke_count,samples_per_candidate_cell=256,baseline_samples=64,expected_hit_sources_verified=all(r['expected_hit_source_verified'] for r in summary),http_failures=sum(r['http_failures'] for r in summary),load_failures=sum(r['load_failures'] for r in summary),save_failures=sum(r['save_failures'] for r in summary),save_skipped_events=sum(r['save_skipped_events'] for r in summary),preemptions=sum(r['preemptions'] for r in summary))
    integrity['fresh_service_boots_verified']=len(set(boots))
    dump(ROOT/'raw/integrity.json',integrity)
    commit=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT/'source',text=True).strip(),status=subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT/'source',text=True),diff_exit=subprocess.run(['git','diff','--exit-code','HEAD'],cwd=ROOT/'source',stdout=subprocess.PIPE).returncode)
    assert commit['head']=='e38d0f96fde24875066dc17f8cad26b1a3b9ad5e' and commit['status']=='' and commit['diff_exit']==0;dump(ROOT/'raw/commit-final.json',commit)
    print(json.dumps(integrity,indent=2));print(json.dumps(recommendations,indent=2))
if __name__=='__main__':main()
