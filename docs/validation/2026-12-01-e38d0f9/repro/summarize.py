#!/usr/bin/env python3
import csv,json,pathlib,re,xml.etree.ElementTree as ET
ROOT=pathlib.Path(__file__).resolve().parents[2];root=ROOT/'output';summaries=[];rows=[];tests=[]
for name in ['ctest-default','ctest-full','pytest-audit']:
    for test in ET.parse(root/'raw'/f'{name}.xml').getroot().iter('testcase'):
        status='FAIL' if test.find('failure') is not None or test.find('error') is not None else 'SKIP' if test.find('skipped') is not None or test.get('status') in ['notrun','disabled'] else 'PASS'
        tests.append(dict(suite=name,name=test.get('name'),classname=test.get('classname'),status=status,seconds=test.get('time'),message='; '.join((x.text or x.get('message','')) for x in test if x.tag in ['failure','error','skipped'])))
for backend in ['uring','spdk']:
    folder=root/'raw'/('benchmark-qwen-'+backend)
    summaries+=json.loads((folder/'summary.json').read_text())
    with (folder/'requests.csv').open() as f:rows+=list(csv.DictReader(f))
for name,values in [('performance-summary.csv',summaries),('performance-requests.csv',rows),('test-results.csv',tests)]:
    with (root/'raw'/name).open('w') as f:
        w=csv.DictWriter(f,fieldnames=list(values[0]));w.writeheader();w.writerows(values)
refs={}
for row in rows:
    key=row['prompt_sha256']
    if key in refs:assert refs[key]==row['output_ids'],row
    else:refs[key]=row['output_ids']
assert len(rows)==180 and len(refs)==30
(root/'raw/performance-integrity.json').write_text(json.dumps(dict(requests=len(rows),identical_prompt_groups=len(refs),six_comparisons_per_prompt=True,all_output_ids_identical_across_modes_and_backends=True,samples_per_mode_backend=30),indent=2))
trace={}
for backend,name in [('uring','strace-uring.log'),('spdk_aio','strace-spdk-aio.log')]:
    lines=(root/'raw'/name).read_text().splitlines();calls=['io_uring_setup','io_uring_register','io_uring_enter','io_setup','io_submit','io_getevents']
    trace[backend]={'call_line_counts':{call:sum(call+'(' in line for line in lines) for call in calls},'first_examples':{call:next((line for line in lines if call+'(' in line),None) for call in calls},'tcp_socket_example':next((line for line in lines if 'socket(AF_INET, SOCK_STREAM' in line),None),'odirect_file_example':next((line for line in lines if re.search(r'\bO_DIRECT\b',line)),None)}
(root/'raw/transport-backend-trace-summary.json').write_text(json.dumps(trace,indent=2))
print(json.dumps(dict(registered_tests={suite:{s:sum(r['suite']==suite and r['status']==s for r in tests) for s in ['PASS','FAIL','SKIP']} for suite in ['ctest-default','ctest-full','pytest-audit']},performance_rows=len(rows),trace_counts={k:v['call_line_counts'] for k,v in trace.items()}),indent=2))
