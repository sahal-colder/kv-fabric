#!/usr/bin/env python3
import csv,datetime,json,pathlib,subprocess,xml.etree.ElementTree as ET
ROOT=pathlib.Path(__file__).resolve().parents[1]
def write_csv(path,rows):
    fields=list(dict.fromkeys(k for r in rows for k in r))
    with path.open('w') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
rows=[];summary=[];tests=[]
for suite in ['ctest','pytest-audit']:
    for t in ET.parse(ROOT/'raw'/f'{suite}.xml').getroot().iter('testcase'):
        status='FAIL' if t.find('failure') is not None or t.find('error') is not None else 'SKIP' if t.find('skipped') is not None or t.get('status') in ['notrun','disabled'] else 'PASS'
        tests.append(dict(suite=suite,name=t.get('name'),status=status,seconds=t.get('time')))
for name in ['rdma-uring','tcp-spdk','rdma-spdk','tcp-uring']:
    folder=ROOT/'raw'/('benchmark-'+name)
    summary.extend(json.loads((folder/'summary.json').read_text()))
    with (folder/'requests.csv').open() as f:rows.extend(csv.DictReader(f))
assert len(rows)==360
references={};counts={}
for r in rows:
    key=r['prompt_sha256'];counts[key]=counts.get(key,0)+1
    if key in references:assert references[key]==r['output_ids'],r
    else:references[key]=r['output_ids']
    assert int(r['computed_prefill_tokens'])==(513 if r['mode']=='full' else 257),r
    assert int(r['read_payload_bytes'])==(9437184 if r['mode']=='shared' else 0),r
    assert int(r['written_payload_bytes'])==(9437184 if r['mode']=='shared' else 0),r
assert len(references)==30 and all(v==12 for v in counts.values())
write_csv(ROOT/'raw/performance-requests.csv',rows);write_csv(ROOT/'raw/performance-summary.csv',summary);write_csv(ROOT/'raw/test-results.csv',tests)
commands=[json.loads(s) for s in (ROOT/'commands.jsonl').read_text().splitlines()]
write_csv(ROOT/'raw/experiment-results.csv',[dict(name=r['name'],exit_code=r['exit_code'],elapsed_s=r['elapsed_s'],log=r['log'],classification='CONFIG_RPING_EXCLUSIVE_SIZE_BOUNDARY' if r['name']=='rping' and r['exit_code']!=0 else 'PASS' if r['exit_code']==0 else 'FAIL') for r in commands])
assert all(r['name']=='rping' for r in commands if r['exit_code']!=0)
integrity=dict(performance_requests=360,rdma_requests=180,tcp_requests=180,unique_prompts=30,comparisons_per_prompt=12,all_output_ids_equal=True,all_expected_hit_sources_verified=True,all_expected_page_read_write_counts_verified=True,registered_tests={suite:{s:sum(t['suite']==suite and t['status']==s for t in tests) for s in ['PASS','FAIL','SKIP']} for suite in ['ctest','pytest-audit']})
(ROOT/'raw/integrity.json').write_text(json.dumps(integrity,indent=2))
commit=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT/'source',text=True).strip(),status=subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT/'source',text=True),diff_exit=subprocess.run(['git','diff','--exit-code','HEAD'],cwd=ROOT/'source',stdout=subprocess.PIPE).returncode)
assert commit['head']=='e38d0f96fde24875066dc17f8cad26b1a3b9ad5e' and commit['status']=='' and commit['diff_exit']==0
(ROOT/'raw/commit-final.json').write_text(json.dumps(commit,indent=2));print(json.dumps(integrity,indent=2))
