#!/usr/bin/env python3
"""Keep the paired queue-pressure follow-up separate from the original matrix."""
import csv,json,pathlib
ROOT=pathlib.Path(__file__).resolve().parents[1]
from summarize import dump,write_csv
def main():
    selection=json.loads((ROOT/'raw/pressure-complete.json').read_text());out=[];checks=[];all_rows=[];boots=[]
    for config in selection['selected']:
        folder=ROOT/'raw'/('pressure-'+config)
        with (folder/'requests.csv').open() as f: rows=list(csv.DictReader(f))
        assert len(rows)==1024 and all(r['status']=='ok' and r['token_ids_match']=='True' for r in rows)
        all_rows.extend(rows)
        summaries=json.loads((folder/'summary.json').read_text());assert len(summaries)==2
        for item in summaries:
            r=dict(item);n=r['n'];assert n==512
            cells=[json.loads(p.read_text()) for p in folder.glob(f'round*-shared/c{r["concurrency"]}/result.json')];assert len(cells)==2
            boots.extend(x['service_before']['boot'] for x in cells)
            r['cache_evictions']=sum(x['cache_evictions'] for x in cells)
            for field in ['crc_failures','io_failures','rejected','quota_rejected']:
                r['service_'+field]=sum(x['service_after'][field]-x['service_before'][field] for x in cells)
                assert r['service_'+field]==0,(config,field)
            r['ttft_p50_ms']=r['ttft_ms']['p50'];r['ttft_p95_ms']=r['ttft_ms']['p95'];r['ttft_p99_ms']=r['ttft_ms']['p99'];r['e2e_p95_ms']=r['e2e_ms']['p95']
            r['new_write_coverage']=r['written_payload_bytes']/(n*16*589824)
            r['requests_with_save_skipped']=sum(int(x['save_skipped_events'])>0 for x in rows if int(x['concurrency'])==r['concurrency'])
            r['expected_hit_source_verified']=(r['sources']==dict(local_compute=n*257,local_cache_hit=0,external_kv_transfer=n*256))
            assert r['expected_hit_source_verified'] and r['http_failures']==r['load_failures']==r['save_failures']==r['preemptions']==0
            r['read_mib_per_request']=r['read_payload_bytes']/1048576/n;r['written_mib_per_request']=r['written_payload_bytes']/1048576/n
            r['read_payload_mib_s']=r['read_mib_per_request']*r['req_s'];r['written_payload_mib_s']=r['written_mib_per_request']*r['req_s']
            out.append(r)
        a,b=sorted(summaries,key=lambda r:r['concurrency']);assert (a['concurrency'],b['concurrency'])==(32,64)
        checks.append(dict(config=config,client32_req_s=a['req_s'],client64_req_s=b['req_s'],gain_fraction=b['req_s']/a['req_s']-1,client32_ttft_p95_ms=a['ttft_ms']['p95'],client64_ttft_p95_ms=b['ttft_ms']['p95'],throughput_winner=64 if b['req_s']>a['req_s'] else 32,knee_95pct_concurrency=32 if a['req_s']>=.95*max(a['req_s'],b['req_s']) else 64,runner_max_num_seqs=32,interpretation='offered HTTP concurrency; runner remains32; finite512-request fill/drain window; no universal optimum claim'))
    assert len(boots)==len(set(boots))==len(selection['selected'])*4
    write_csv(ROOT/'raw/pressure-performance-summary.csv',out);write_csv(ROOT/'raw/pressure-comparison.csv',checks);write_csv(ROOT/'raw/pressure-all-requests.csv',all_rows)
    dump(ROOT/'raw/pressure-performance-summary.json',out);dump(ROOT/'raw/pressure-comparison.json',checks)
    dump(ROOT/'raw/pressure-integrity.json',dict(requests=len(all_rows),cells=len(out),all_output_token_ids_match=True,all_expected_hit_sources_verified=True,http_load_save_failures=0,preemptions=0))
    print(json.dumps(checks,indent=2))
if __name__=='__main__':main()
