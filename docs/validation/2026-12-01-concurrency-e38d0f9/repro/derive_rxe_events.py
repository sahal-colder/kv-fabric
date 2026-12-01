#!/usr/bin/env python3
"""Preserve observed RXE counter changes; nearby file times are not causal proof."""
import csv,datetime,json,pathlib
ROOT=pathlib.Path(__file__).resolve().parents[1]
def main():
    rows=list(csv.DictReader((ROOT/'environment/rxe-gpu-telemetry.csv').open()));events=[]
    results=list((ROOT/'raw').glob('pressure-*/round*-*/c*/result.json'))
    for a,b in zip(rows,rows[1:]):
        for k in ['send_err','retry_exceeded_err','completer_retry_err']:
            delta=int(b[k])-int(a[k])
            if not delta:continue
            when=datetime.datetime.fromisoformat(b['utc']).timestamp();near=sorted(results,key=lambda p:abs(p.stat().st_mtime-when))[:2]
            events.append(dict(counter=k,increment=delta,interval_utc=[a['utc'],b['utc']],nearby_result_files=[dict(path=str(p.relative_to(ROOT)),result_write_utc=datetime.datetime.fromtimestamp(p.stat().st_mtime,datetime.timezone.utc).isoformat(),seconds_to_sample=p.stat().st_mtime-when) for p in near],interpretation='2-second counter observation window; nearby result file times do not identify the RPC or prove cause; may include warmup/teardown'))
    (ROOT/'raw/rxe-counter-observations.json').write_text(json.dumps(events,indent=2)+'\n')
    print(json.dumps(dict(counter_change_intervals=len(events),increments=sum(x['increment'] for x in events))))
if __name__=='__main__':main()
