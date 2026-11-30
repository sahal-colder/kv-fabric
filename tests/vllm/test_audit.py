"""Connector method regressions without claiming a real vLLM scheduler run."""
import ast
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field
import json
import logging
import math
import os
from pathlib import Path
from threading import Lock
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]

@pytest.fixture
def connector():
    # Compile the actual method bodies with minimal base classes. vLLM/nvtx are
    # optional dependencies; these tests deliberately do not emulate inference.
    path = ROOT / "integrations/vllm/kvfabric_vllm/connector.py"
    tree = ast.parse(path.read_text())
    tree.body = [item for item in tree.body if isinstance(item, (ast.ClassDef, ast.FunctionDef))]
    ns = dict(dataclass=dataclass, field=field, json=json, Lock=Lock, os=os, time=time, math=math,
              logger=logging.getLogger("audit"), KVConnectorBase_V1=object,
              KVConnectorMetadata=object, gpu_sync_allowed=nullcontext,
              nvtx=SimpleNamespace(annotate=lambda *a: nullcontext()),
              KVConnectorTransferResults=lambda: SimpleNamespace(finished_recving=set(), failed_recving=set()))
    exec(compile(tree, str(path), "exec"), ns)
    cls = ns["KVFabricConnector"]
    obj = cls.__new__(cls)
    obj._disable_save = False
    obj._snapshot_export = None
    obj._block = 16
    obj._requests = {}
    obj._failed_loads = set()
    obj._lookups = {}
    obj._metrics = None
    obj._metrics_lock = Lock()
    obj._tier = "cpu"
    obj._scheduled_loads = []
    obj._receiving = {}
    obj._invalid = set()
    obj._save_prefix_pages = 0
    obj._cuda_load_pipeline = False
    return obj

def test_metrics_concurrent(connector, tmp_path):
    connector._metrics = tmp_path / "metrics.jsonl"
    def record(lane):
        for i in range(1000):
            connector._record("parallel", lane=lane, index=i)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(record, range(4)))
    lines = [json.loads(line) for line in connector._metrics.read_text().splitlines()]
    assert len(lines) == 4000
    assert len({(x["lane"], x["index"]) for x in lines}) == 4000

@pytest.mark.parametrize("computed,matched,expected", [(5,2,27),(16,2,32),(5,0,0),(31,1,1)])
def test_partial_blocks(connector, computed, matched, expected):
    request = SimpleNamespace(request_id="r", num_prompt_tokens=100, prompt_token_ids=list(range(100)),
                              skip_reading_prefix_cache=False, num_computed_tokens=computed)
    connector._requests["r"] = request
    f = Future();f.set_result(matched)
    connector._lookups["r"] = (computed, f)
    assert connector.get_num_new_matched_tokens(request, computed) == (expected, bool(expected))
    if expected:
        blocks = SimpleNamespace(get_block_ids=lambda: [list(range(7))])
        connector.update_state_after_alloc(request, blocks, expected)
        item = connector._scheduled_loads[0]
        assert item.first == computed//16
        assert len(item.blocks) == matched

@pytest.mark.parametrize("computed,matched", [(16, 2), (31, 1), (4096, 256), (5424, 173)])
def test_gpu_prefix_hit_uses_scheduler_position(connector, computed, matched):
    tokens = list(range(16384))
    request = SimpleNamespace(request_id="r", num_prompt_tokens=len(tokens),
        prompt_token_ids=tokens, skip_reading_prefix_cache=False, num_computed_tokens=0)
    connector._requests["r"] = request
    future = Future(); future.set_result(matched)
    connector._executor = SimpleNamespace(submit=lambda *args: future)
    assert connector.get_num_new_matched_tokens(request, computed) == (None, False)
    available, asynchronous = connector.get_num_new_matched_tokens(request, computed)
    assert asynchronous and available == matched * 16 - computed % 16
    physical = list(reversed(range(1024)))
    connector.update_state_after_alloc(
        request, SimpleNamespace(get_block_ids=lambda: [physical]), available)
    item = connector._scheduled_loads[0]
    first = computed // 16
    end = first + matched
    assert item.first == first
    assert item.blocks == physical[first:end]
    assert item.tokens == tokens[:end * 16]

@pytest.mark.parametrize("error", [ValueError("lookup"), RuntimeError("lookup")])
def test_lookup_future_exception(connector, error):
    request = SimpleNamespace(request_id="r", num_prompt_tokens=64, skip_reading_prefix_cache=False)
    connector._requests["r"] = request
    f=Future();f.set_exception(error);connector._lookups["r"]=(0,f)
    assert connector.get_num_new_matched_tokens(request,0)==(0,False)
    assert "r" in connector._failed_loads

def test_missing_prior(connector):
    request=SimpleNamespace(request_id="r", num_computed_tokens=5, prompt_token_ids=list(range(64)))
    connector.update_state_after_alloc(request,SimpleNamespace(get_block_ids=lambda:[[10,11,12,13]]),27)
    assert connector._scheduled_loads[0].blocks==[10,11]

def test_receive_future_exception(connector):
    f=Future();f.set_exception(ValueError("receive"))
    connector._receiving["r"]=(SimpleNamespace(blocks=[3,4]),f)
    results=connector.get_transfer_results(set())
    assert results.failed_recving==results.finished_recving=={"r"}
    assert connector.get_block_ids_with_load_errors()=={3,4}

def test_background_publish_exception_reported(connector):
    def broken(*args): raise ValueError("publish")
    connector._bridge=SimpleNamespace(chain=broken)
    events=[];connector._record=lambda event,**data: events.append((event,data))
    item=SimpleNamespace(request_id="r",tokens=[1,2])
    connector._publish_window(item,0,1,None,SimpleNamespace(synchronize=lambda:None))
    assert [e for e,_ in events]==["save_failure","save_complete"]


@pytest.mark.parametrize("first,limit,expected", [(0,3,[(0,2),(2,1)]),
    (2,3,[(2,1)]),(3,3,[]),(4,3,[]),(0,0,[(0,2),(2,2),(4,1)])])
def test_legacy_save_prefix_limit(connector, first, limit, expected):
    copies, published = [], []
    class Stage:
        def __getitem__(self, index):
            return SimpleNamespace(copy_=lambda data, **kw: copies.append(data))
        def data_ptr(self):
            return 4096
    item = SimpleNamespace(request_id="r", first=first, blocks=list(range(5)), tokens=list(range(160)))
    connector._get_connector_metadata = lambda: SimpleNamespace(saves=[item])
    connector._cuda = None
    connector._device = 0
    connector._tensors = [list(range(5))]
    connector._write_stage = Stage()
    connector._save_prefix_pages = limit
    connector._bridge = SimpleNamespace(window=2, chain=lambda _: ([], []),
        transfer=lambda ids, hashes, start, count, ptr: published.append((start,count)) or 0)
    connector.wait_for_save.__func__.__globals__["torch"] = SimpleNamespace(cuda=SimpleNamespace(
        current_stream=lambda _: SimpleNamespace(synchronize=lambda: None)))
    connector.wait_for_save()
    assert published == expected
    assert len(copies) == sum(count for _, count in expected)


@pytest.fixture
def pipeline(connector):
    log, active, pending = [], set(), []
    class Event:
        def __init__(self, slot):
            self.slot = slot
            active.add(slot)
        def synchronize(self):
            log.append(("sync", self.slot))
            active.discard(self.slot)
    class Stage:
        def __init__(self, ptr): self.ptr = ptr
        def data_ptr(self): return self.ptr
    class Stream:
        def synchronize(self):
            log.append(("stream_sync",))
            active.clear()
    def load_owned(hashes, first, count, timeout, ptr):
        assert ptr not in active, "host slot overwritten before its GPU copy completed"
        log.append(("fetch", first, count, ptr))
        return count
    def load_async(slot, blocks, stream):
        ptr = slot[0].data_ptr()
        log.append(("enqueue", tuple(blocks), ptr))
        event = Event(ptr)
        pending.append(event)
        return event
    connector._bridge = SimpleNamespace(chain=lambda _: ([], []), window=1,
        spec=SimpleNamespace(layers=1, layer_bytes=4), load_owned=load_owned,
        describe=lambda status: f"status {status}", transfer=lambda *a, **k: 0)
    connector._cuda = SimpleNamespace(pages=2, load_async=load_async)
    connector._read_slots = [(Stage(4096),), (Stage(8192),)]
    connector._rdma_pipeline = False
    connector._direct_receive = False
    connector._load_ms = 10000
    connector._device = 0
    connector._load_stream = Stream()
    connector._verify = False
    connector._load_pipeline.__func__.__globals__["torch"] = SimpleNamespace(cuda=SimpleNamespace(
        device=lambda _: nullcontext(), stream=lambda _: nullcontext()))
    item = SimpleNamespace(request_id="r", first=3, blocks=list(range(7)), tokens=list(range(160)))
    return connector, item, log, active, pending


def test_pipeline_overlaps_and_drains(pipeline):
    obj, item, log, active, _ = pipeline
    assert obj._load_pipeline(item) == (None, 0)
    fetch = [x for x in log if x[0] == "fetch"]
    assert [x[1:3] for x in fetch] == [(3,2),(5,2),(7,2),(9,1)]
    assert log.index(fetch[1]) < log.index(("sync",4096)) < log.index(fetch[2])
    assert not active and log[-1] == ("stream_sync",)


@pytest.mark.parametrize("failure", ["status", "fetch_exception", "enqueue_exception"])
def test_pipeline_failure_drains_previous_copies(pipeline, failure):
    obj, item, log, active, _ = pipeline
    owned = obj._bridge.load_owned
    enqueue = obj._cuda.load_async
    def load_owned(hashes, first, count, timeout, ptr):
        if first == 5:
            if failure == "status": return 0
            if failure == "fetch_exception": raise ValueError("fetch failed")
        return owned(hashes, first, count, timeout, ptr)
    def load_async(slot, blocks, stream):
        result = enqueue(slot, blocks, stream)
        if blocks[0] == 2 and failure == "enqueue_exception":
            # Simulate H2D enqueued but event recording failing: stream drain is required.
            raise ValueError("event record failed")
        return result
    obj._bridge.load_owned = load_owned
    obj._bridge.transfer = lambda *a, **k: 7
    obj._cuda.load_async = load_async
    if failure == "status": assert obj._load_pipeline(item) == ("status 7",0)
    else:
        with pytest.raises(ValueError): obj._load_pipeline(item)
    assert not active and log[-1] == ("stream_sync",)


def test_pipeline_owned_miss_falls_back_with_correct_offsets(pipeline):
    obj, item, log, active, _ = pipeline
    calls = []
    obj._bridge.load_owned = lambda *a: 1
    obj._bridge.transfer = lambda ids, hashes, first, count, ptr, timeout, **kw: calls.append((first,count,ptr)) or 0
    assert obj._load_pipeline(item) == (None,0)
    assert calls == [(4,1,4100),(6,1,8196),(8,1,4100)]
    assert not active


def test_rdma_pipeline_keeps_direct_receive_path(pipeline):
    obj, item, log, active, _ = pipeline
    obj._rdma_pipeline = True
    obj._read_chunk_pages = 2
    def unexpected_owned(*args): raise AssertionError("RDMA must use direct receive")
    def transfer(ids, hashes, first, count, ptr, timeout, *, direct):
        assert direct
        log.append(("direct",first,count,ptr))
        return 0
    obj._bridge.load_owned = unexpected_owned
    obj._bridge.transfer = transfer
    assert obj._load_pipeline(item) == (None,0)
    assert [x[1:3] for x in log if x[0] == "direct"] == [(3,2),(5,2),(7,2),(9,1)]
    assert not active and log[-1] == ("stream_sync",)


def test_pipeline_timeout_still_drains(pipeline):
    obj, item, log, active, _ = pipeline
    obj._load_ms = 1
    load_async = obj._cuda.load_async
    def slow_enqueue(*args):
        event = load_async(*args)
        time.sleep(.002)
        return event
    obj._cuda.load_async = slow_enqueue
    assert obj._load_pipeline(item) == ("timeout",0)
    assert not active and log[-1] == ("stream_sync",)
