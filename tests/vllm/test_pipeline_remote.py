#!/usr/bin/env python3
"""Real TCP fallback into double-buffered CUDA slots; no inference timing."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "integrations/vllm")]

import torch
from bench_vllm_kv import directory
from kvfabric_vllm.bridge import Bridge, Spec
from kvfabric_vllm.connector import KVFabricConnector, Transfer
from kvfabric_vllm.cuda_pages import CudaPages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.build = args.build.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    torch.set_num_threads(2)
    layers, pages, shape = 36, 32, (2, 16, 2, 128)
    stride = layers * 16384
    raw = random.Random(904).randbytes(pages * stride)
    source_data = ctypes.create_string_buffer(raw, len(raw))
    tensors = [torch.empty((48, *shape), dtype=torch.bfloat16, device="cuda")
               for _ in range(layers)]
    blocks = list(range(48))
    random.Random(81).shuffle(blocks)
    blocks = blocks[:pages]
    records = []
    library = str(args.build / "src/integration/libkvf_vllm.so")
    with directory(args.build / "bin/kvfabricd", args.out / "directory.log") as control:
        for tier in ("cpu", "disk"):
            spec = Spec(control.encode(), b"pipeline-remote-regression", tier.encode(), 16, layers, 16384)
            source = Bridge(library, spec)
            path = args.out / "private-source.bin"
            try:
                mode = source.open("pipeline-source", os.fsencode(path) if tier == "disk" else None, 64, 4)
                assert mode == ("cpu" if tier == "cpu" else "direct-uring-fixed"), mode
                tokens = list(range(pages * 16))
                ids, hashes = source.chain(tokens)
                for first in range(0, pages, source.window):
                    assert source.transfer(ids, hashes, first, source.window,
                        ctypes.addressof(source_data) + first * stride) == 0
                for direct in (False, True):
                    for repeat in range(3):
                        sink = Bridge(library, spec)
                        try:
                            sink.open(f"pipeline-sink-{int(direct)}-{repeat}", None, 64, 4)
                            obj = KVFabricConnector.__new__(KVFabricConnector)
                            obj._bridge = sink
                            obj._cuda = CudaPages(sink.lib, tensors, shape, 8)
                            obj._read_slots = [obj._cuda.slot(), obj._cuda.slot()]
                            obj._read_slot = obj._read_slots[0]
                            obj._rdma_pipeline = False
                            obj._cuda_load_pipeline = True
                            obj._direct_receive = direct
                            obj._load_ms = 10000
                            obj._device = torch.device("cuda:0")
                            obj._load_stream = torch.cuda.Stream()
                            obj._verify = False
                            obj._record = lambda *a, **kw: None
                            owned = sink.load_owned
                            results = []

                            def fetch(*arguments):
                                count = owned(*arguments)
                                results.append(count)
                                return count

                            sink.load_owned = fetch
                            assert obj._load_impl(Transfer("remote", tokens, 0, blocks)) == (None, 0)
                            assert results == [0, 0, 0, 0], results
                            checked = bytearray()
                            with torch.cuda.stream(obj._load_stream):
                                for first in range(0, pages, 8):
                                    slot = obj._read_slot
                                    obj._cuda.launch(slot, blocks[first:first + 8], obj._load_stream, gather=True)
                                    slot[0].copy_(slot[1], non_blocking=True)
                                    obj._load_stream.synchronize()
                                    checked.extend(memoryview(slot[0].view(torch.uint8).numpy()).cast("B"))
                            assert checked == raw
                            records.append(dict(tier=tier, source_mode=mode, repeat=repeat,
                                direct_receive=direct, transport="TCP", owned_misses=4,
                                verified_gpu_bytes=len(raw)))
                            print(json.dumps(records[-1]), flush=True)
                        finally:
                            sink.close()
            finally:
                source.close()
                path.unlink(missing_ok=True)
    (args.out / "summary.json").write_text(json.dumps(dict(passed=True, cases=records), indent=2))


if __name__ == "__main__":
    main()
