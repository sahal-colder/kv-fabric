#!/usr/bin/env python3
import json,pathlib,subprocess,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
server_command=['rping','-s','-a','192.0.2.201','-p','7471','-C','10','-S','32768','-V','-d']
client_command=['rping','-c','-a','192.0.2.201','-p','7471','-C','10','-S','32768','-V','-d']
row=dict(server_command=server_command,client_command=client_command,transport='same-host stock Soft-RoCE RXE over dedicated veth; no physical HCA')
with (ROOT/'logs/rping-server.log').open('w') as f:
    server=subprocess.Popen(server_command,stdout=f,stderr=subprocess.STDOUT)
    try:
        time.sleep(.3)
        result=subprocess.run(client_command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=25)
        (ROOT/'logs/rping-client.log').write_text(result.stdout);row['client_exit_code']=result.returncode
        assert result.returncode==0,result.stdout
        server.wait(timeout=10);row['server_exit_code']=server.returncode;assert server.returncode==0
        row['passed']=True;row['roundtrips']=10;row['payload_bytes_per_roundtrip']=32768
    finally:
        if server.poll() is None:server.terminate();server.wait(timeout=10)
        (ROOT/'raw/rping-result.json').write_text(json.dumps(row,indent=2))
print('RXE rping 10 x 32768-byte verified roundtrips PASS')
