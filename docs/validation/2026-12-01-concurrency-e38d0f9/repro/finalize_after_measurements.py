#!/usr/bin/env python3
import datetime,json,pathlib,shutil,subprocess,time,xml.etree.ElementTree as ET
ROOT=pathlib.Path(__file__).resolve().parents[1]
for _ in range(7200):
    if (ROOT/'raw/pressure-complete.json').exists():break
    time.sleep(2)
else:raise TimeoutError('pressure follow-up not complete')
def run(name,cmd):
    subprocess.run(['python3',str(ROOT/'repro/run_logged.py'),'--timeout','1800',name,'--']+cmd,check=True)
run('transport-proof',['/usr/bin/python3',str(ROOT/'repro/transport_probe.py')])
run('ctest',['ctest','--test-dir','../build','--output-on-failure','--output-junit','../raw/ctest.xml','-j1'])
shutil.copy2(ROOT/'build/Testing/Temporary/LastTest.log',ROOT/'raw/ctest-LastTest.log')
run('pytest-audit',['/usr/bin/python3','-m','pytest','-v','-ra','tests/vllm/test_audit.py','--junitxml=../raw/pytest-audit.xml'])
run('summarize',['python3',str(ROOT/'repro/summarize.py')])
run('summarize-pressure',['python3',str(ROOT/'repro/summarize_pressure.py')])
run('plot',['python3',str(ROOT/'repro/plot_results.py')])
results=[]
for suite in ['ctest','pytest-audit']:
    tree=ET.parse(ROOT/'raw'/f'{suite}.xml')
    for case in tree.findall('.//testcase'):
        status='fail' if case.find('failure') is not None or case.find('error') is not None else 'skip' if case.find('skipped') is not None else 'pass'
        results.append(dict(suite=suite,name=case.get('name'),classname=case.get('classname'),status=status,time_s=case.get('time')))
(ROOT/'raw/test-results.json').write_text(json.dumps(results,indent=2)+'\n')
from summarize import write_csv
write_csv(ROOT/'raw/test-results.csv',results)
assert len(results)==74 and all(r['status']=='pass' for r in results),results
(ROOT/'raw/stop-monitor').touch()
time.sleep(3)
(ROOT/'raw/request-cleanup').touch()
for _ in range(30):
    if (ROOT/'raw/cleanup-complete.txt').exists():break
    time.sleep(1)
assert (ROOT/'raw/cleanup-complete.txt').exists()
assert not any(pathlib.Path(p).exists() for p in ['/sys/class/infiniband/kvfrxe0','/sys/class/net/kvfrdma0','/sys/class/net/kvfrdma1'])
(ROOT/'raw/finalized.json').write_text(json.dumps(dict(complete=True,utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),test_count=len(results),temporary_rdma_devices_removed=True),indent=2)+'\n')
print('All measurements, regressions, summaries and cleanup complete',flush=True)
