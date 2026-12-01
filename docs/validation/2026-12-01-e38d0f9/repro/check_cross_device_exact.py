#!/usr/bin/env python3
"""Minimal reproduction of the supplemental cross-device exactness assertion."""
import json,pathlib
out=pathlib.Path(__file__).resolve().parents[1]
r=json.loads((out/'raw/nano-cross-device.json').read_text())
assert r['output_ids_identical']
assert r['exact_page_hashes_identical'],r
