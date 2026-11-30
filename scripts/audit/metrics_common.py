import json,time,hashlib,urllib.request
HTTP=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def generate(url,ids,new):
 body=json.dumps(dict(model='kvf-bench',prompt=ids,max_tokens=new,temperature=0,ignore_eos=True,seed=123,stream=True,return_token_ids=True,stream_options=dict(include_usage=True))).encode()
 req=urllib.request.Request(url+'/v1/completions',body,{'Content-Type':'application/json'})
 stamps=[];chunks=[];output=[];request_id=None;start=time.monotonic_ns()
 with HTTP.open(req,timeout=240) as response:
  for line in response:
   if not line.startswith(b'data: ') or line.startswith(b'data: [DONE]'):continue
   event=json.loads(line[6:]);request_id=event.get('id',request_id)
   for choice in event.get('choices',[]):
    tokens=choice.get('token_ids') or []
    if tokens:stamps.append(time.monotonic_ns());chunks.append(len(tokens));output.extend(tokens)
 end=time.monotonic_ns()
 assert len(output)==new,(request_id,len(output),new)
 return dict(request_id=request_id,prompt_tokens=len(ids),output_tokens=new,output_ids=output,prompt_sha256=hashlib.sha256(json.dumps(ids,separators=(',',':')).encode()).hexdigest(),start_ns=start,first_ns=stamps[0],last_ns=stamps[-1],end_ns=end,ttft_ms=(stamps[0]-start)/1e6,ttlt_ms=(stamps[-1]-start)/1e6,ttot_ms=(end-start)/1e6,tpot_ms=(stamps[-1]-stamps[0])/(new-1)/1e6 if new>1 else None,itl_chunk_ms=[(b-a)/1e6 for a,b in zip(stamps,stamps[1:])],output_chunk_sizes=chunks)
