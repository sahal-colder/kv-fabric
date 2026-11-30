#!/usr/bin/python3
"""Two simultaneously live vLLM Workers on one 8-GiB GPU using a tiny fixture.
Qwen correctness is tested independently; this generated model tests concurrency,
not language quality or production model throughput.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'integrations/vllm')]
from bench_vllm_kv import generate,get,kvfabric_config,server,wait_kvf_idle,token_sources
from kvfabric_vllm.bridge import Bridge,Spec


def prepare(path):
    import torch
    from transformers import LlamaConfig,LlamaForCausalLM,PreTrainedTokenizerFast
    from tokenizers import Tokenizer,models,pre_tokenizers
    path.mkdir(parents=True,exist_ok=False);torch.manual_seed(20261129)
    model=LlamaForCausalLM(LlamaConfig(vocab_size=512,hidden_size=128,intermediate_size=256,
        num_hidden_layers=2,num_attention_heads=4,num_key_value_heads=2,max_position_embeddings=2048,
        bos_token_id=1,eos_token_id=2,pad_token_id=0))
    model.save_pretrained(path)
    vocab={f't{i}':i for i in range(512)};tokenizer=Tokenizer(models.WordLevel(vocab,unk_token='t0'))
    tokenizer.pre_tokenizer=pre_tokenizers.Whitespace()
    PreTrainedTokenizerFast(tokenizer_object=tokenizer,unk_token='t0',bos_token='t1',eos_token='t2',pad_token='t0').save_pretrained(path)
    print(path)


def main(a):
    import psutil
    a.out.mkdir(parents=True,exist_ok=False);model=str(a.model.resolve())
    lib=str((a.build/'src/integration/libkvf_vllm.so').resolve())
    checkpoint=hashlib.sha256((a.model/'model.safetensors').read_bytes()).hexdigest()
    probe=Bridge(lib,Spec(b'127.0.0.1:1',b'probe',b'probe',16,1,4096),{'endpoint':a.endpoint})
    initial=probe.store.stats();tokens=[100+i%200 for i in range(513)]
    def opts(folder,producer):
        return ['--no-enable-prefix-caching']+kvfabric_config(dict(library=lib,checkpoint_id=checkpoint,
            shared_store=dict(endpoint=a.endpoint),cuda_batch=True,disable_save=not producer,
            save_prefix_tokens=512,metrics_file=str((a.out/folder/'events.jsonl').resolve())))
    env=dict(VLLM_BATCH_INVARIANT='1',VLLM_NO_USAGE_STATS='1',OMP_NUM_THREADS='2')
    (a.out/'producer').mkdir();(a.out/'consumer').mkdir()
    with ExitStack() as all_servers:
        producer=ExitStack();all_servers.callback(producer.close)
        source=producer.enter_context(server(model,a.out/'producer/vllm.log',544,16*1024*1024,1,opts('producer',True),env))
        reference=generate(source,tokens,8);wait_kvf_idle(a.out/'producer/events.jsonl')
        source_pids=[p.pid for p in psutil.Process().children() if 'serve' in p.cmdline() and model in p.cmdline()]
        target=all_servers.enter_context(server(model,a.out/'consumer/vllm.log',544,16*1024*1024,1,opts('consumer',False),env))
        live=[p.pid for p in psutil.Process().children() if 'serve' in p.cmdline() and model in p.cmdline()]
        assert len(live)==2,(source_pids,live)
        gate=threading.Barrier(2)
        def request(url):
            gate.wait();row=generate(url,tokens,8);row['response_end_ns']=time.perf_counter_ns();return row
        with ThreadPoolExecutor(max_workers=2) as callers:
            left=callers.submit(request,source);right=callers.submit(request,target)
            concurrent_source,first=left.result(),right.result()
        assert concurrent_source['output_ids']==first['output_ids']==reference['output_ids']
        overlap=max(concurrent_source['start_monotonic_ns'],first['start_monotonic_ns'])<min(concurrent_source['response_end_ns'],first['response_end_ns'])
        assert overlap,'model request intervals did not overlap'
        producer.close();assert all(not psutil.pid_exists(pid) for pid in source_pids)
        second=generate(target,tokens,8);assert second['output_ids']==reference['output_ids']
        for _ in range(30):
            metrics=get(target+'/metrics').decode();sources=token_sources(metrics)
            if sum(sources.values())==1026:break
            time.sleep(.1)
        (a.out/'consumer/metrics.txt').write_text(metrics)
        assert sources.get('external_kv_transfer')==1024,sources
        assert sources.get('local_compute')==2,sources
        final=probe.store.stats();assert final['boot']==initial['boot'] and final['written_pages']==32,final
    result=dict(two_simultaneously_live_model_servers=live,producer_exited_consumer_kept_running=True,
        concurrent_request_intervals_overlap=overlap,concurrent_producer_request=concurrent_source,
        checkpoint_sha256=checkpoint,token_sources=sources,output_ids_match=True,
        reference=reference,consumer_before_producer_exit=first,consumer_after_producer_exit=second,
        service_before=initial,service_after=final,
        scope='generated 2-layer Llama correctness fixture; no pretrained quality or performance claim')
    (a.out/'validation.json').write_text(json.dumps(result,indent=2)+'\n');print('two concurrent vLLM Workers and producer exit: PASS')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--prepare-model',type=Path)
    p.add_argument('--model',type=Path);p.add_argument('--endpoint');p.add_argument('--out',type=Path)
    p.add_argument('--build',type=Path,default=ROOT/'build-restart')
    a=p.parse_args()
    if a.prepare_model:prepare(a.prepare_model)
    else:
        assert a.model and a.endpoint and a.out
        main(a)
