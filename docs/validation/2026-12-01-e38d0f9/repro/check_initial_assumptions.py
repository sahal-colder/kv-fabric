#!/usr/bin/env python3
"""Small reproductions of the two supplementary harness configuration errors."""
import argparse,json,pathlib
OUT=pathlib.Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser();p.add_argument('case',choices=['nano-import-counter','vllm-page-geometry']);a=p.parse_args()
if a.case=='nano-import-counter':
    rows=[json.loads(x) for x in (OUT/'raw/nano-cpu-initial/transcript.jsonl').read_text().splitlines()]
    r=next(json.loads(x['line']) for x in reversed(rows) if x['event']=='stdout' and x['line'].startswith('{'))
    assert r['remote_hit_pages']==5 and r['remote_prefetch_failures']==1,r
else:
    path=OUT/'raw/vllm-faults-initial/publisher/export'
    spec=json.loads((path/'spec.json').read_text());data=(path/'kv.bin').read_bytes()
    print(dict(actual_client_page_bytes=spec['layers']*spec['layer_bytes'],export_bytes=len(data),configured_service_max_page_bytes=16384))
    assert len(data)==32*16384
