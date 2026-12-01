#!/usr/bin/env python3
"""Verify every original evidence byte, including archive members."""
import gzip,hashlib,json,pathlib,sys,tarfile
ROOT=pathlib.Path(__file__).resolve().parents[1]
def main():
    package=pathlib.Path(sys.argv[1]);inventory=json.loads((package/'PACKAGING.json').read_text());count=0
    handles={}
    try:
        for item in inventory['files']:
            if 'archive' in item:
                name=item['archive']
                if name not in handles:handles[name]=tarfile.open(package/name,'r:gz')
                data=handles[name].extractfile(item['member']).read()
            else:
                data=(package/item['published']).read_bytes()
                if item.get('compression')=='gzip':data=gzip.decompress(data)
            assert len(data)==item['bytes'] and hashlib.sha256(data).hexdigest()==item['sha256'],item
            original=ROOT/item['original'];assert original.read_bytes()==data,item
            count+=1
        for line in (package/'SHA256SUMS').read_text().splitlines():
            expected,name=line.split('  ',1);assert hashlib.sha256((package/name).read_bytes()).hexdigest()==expected,name
    finally:
        for f in handles.values():f.close()
    print(json.dumps(dict(evidence_files_verified=count,all_original_bytes_match=True,package=str(package))))
if __name__=='__main__':main()
