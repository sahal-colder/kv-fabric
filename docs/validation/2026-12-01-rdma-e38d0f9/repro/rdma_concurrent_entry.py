#!/usr/bin/env python3
"""Run the fixed original concurrent test with only the network selection changed."""
import argparse,pathlib,sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source/scripts'))
import test_shared_kv_concurrent as original
original_bridge=original.Bridge
original_config=original.kvfabric_config
def rdma_bridge(lib,spec,options):return original_bridge(lib,spec,dict(options,network='rdma'))
def rdma_config(extra):
    extra=dict(extra);extra['shared_store']=dict(extra['shared_store'],network='rdma');return original_config(extra)
original.Bridge=rdma_bridge;original.kvfabric_config=rdma_config
p=argparse.ArgumentParser();p.add_argument('--endpoint',required=True);a=p.parse_args()
args=argparse.Namespace(out=ROOT/'raw/concurrent/test',model=ROOT/'raw/tiny-llama',build=ROOT/'build',endpoint=a.endpoint)
original.main(args)
