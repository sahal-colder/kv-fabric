#!/usr/bin/env python3
import argparse,datetime,json,os,pathlib,shlex,signal,subprocess,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser();p.add_argument('name');p.add_argument('--timeout',type=int,default=1200);p.add_argument('command',nargs=argparse.REMAINDER);a=p.parse_args()
cmd=a.command[1:] if a.command[:1]==['--'] else a.command
assert subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT/'source',text=True).strip()=='e38d0f96fde24875066dc17f8cad26b1a3b9ad5e'
start=time.time();row=dict(name=a.name,command=cmd,cwd=str(ROOT/'source'),start_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),log=str(ROOT/'logs'/f'{a.name}.log'))
with open(row['log'],'w') as f:
    f.write('$ '+shlex.join(cmd)+'\n');f.flush();child=subprocess.Popen(cmd,cwd=ROOT/'source',stdout=f,stderr=subprocess.STDOUT,start_new_session=True);row['pid']=child.pid
    try:row['exit_code']=child.wait(timeout=a.timeout)
    except subprocess.TimeoutExpired:
        row['timeout']=True;os.killpg(child.pid,signal.SIGTERM)
        try:child.wait(timeout=10)
        except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait()
        row['exit_code']=child.returncode
row['elapsed_s']=time.time()-start
with (ROOT/'commands.jsonl').open('a') as f:f.write(json.dumps(row)+'\n')
print(json.dumps(row),flush=True);raise SystemExit(max(0,row['exit_code']) if row['exit_code']>=0 else 1)
