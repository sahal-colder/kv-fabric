#!/usr/bin/env python3
import argparse, datetime, json, os, pathlib, shlex, signal, subprocess, time

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / 'output'
p = argparse.ArgumentParser()
p.add_argument('name')
p.add_argument('--cwd', default=str(ROOT/'source'))
p.add_argument('--timeout', type=int, default=1200)
p.add_argument('command', nargs=argparse.REMAINDER)
a = p.parse_args()
cmd = a.command[1:] if a.command[:1] == ['--'] else a.command
assert cmd
assert subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT/'source',text=True).strip() == 'e38d0f96fde24875066dc17f8cad26b1a3b9ad5e'
start = time.time()
record = dict(name=a.name, command=cmd, cwd=a.cwd, start_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(), log=str(OUT/'logs'/f'{a.name}.log'))
with open(record['log'],'w') as log:
    log.write('$ '+shlex.join(cmd)+'\n');log.flush()
    child = subprocess.Popen(cmd,cwd=a.cwd,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
    record['pid'] = child.pid
    try: record['exit_code'] = child.wait(timeout=a.timeout)
    except subprocess.TimeoutExpired:
        record['timeout'] = True
        os.killpg(child.pid,signal.SIGTERM)
        try: child.wait(timeout=10)
        except subprocess.TimeoutExpired: os.killpg(child.pid,signal.SIGKILL);child.wait()
        record['exit_code'] = child.returncode
record['elapsed_s'] = time.time()-start
with (OUT/'commands.jsonl').open('a') as f:f.write(json.dumps(record)+'\n')
print(json.dumps(record),flush=True)
raise SystemExit(record['exit_code'] if record['exit_code'] >= 0 else 1)
