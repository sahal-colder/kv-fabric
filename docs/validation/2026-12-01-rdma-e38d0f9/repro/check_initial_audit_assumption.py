#!/usr/bin/env python3
import json,pathlib
root=pathlib.Path(__file__).resolve().parents[1]
data=[json.loads(p.read_text()) for p in (root/'raw/rsocket-audit').glob('*.json')]
active=[r for r in data if r['rsend_calls']>0 and r['rrecv_calls']>0]
assert len(active)>=6,{'observed':len(active),'processes':active}
