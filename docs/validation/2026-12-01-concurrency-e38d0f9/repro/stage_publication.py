#!/usr/bin/env python3
"""Lossless evidence packaging, then prepare a locally verified Git tree."""
import gzip,hashlib,io,json,pathlib,shutil,subprocess,tarfile
ROOT=pathlib.Path(__file__).resolve().parents[1];CHECKOUT=ROOT/'publication-checkout';REL=pathlib.Path('docs/validation/2026-12-01-concurrency-e38d0f9');OUT=CHECKOUT/REL
def sha(data):return hashlib.sha256(data).hexdigest()
def main():
    assert json.loads((ROOT/'raw/finalized.json').read_text())['complete']
    assert not OUT.exists();OUT.mkdir(parents=True)
    entries=[];omitted=[]
    def copy(src,dst):
        dst.parent.mkdir(parents=True,exist_ok=True);data=src.read_bytes();dst.write_bytes(data);entries.append(dict(original=str(src.relative_to(ROOT)),published=str(dst.relative_to(OUT)),bytes=len(data),sha256=sha(data)))
    def archive(files,target,base):
        target.parent.mkdir(parents=True,exist_ok=True)
        with target.open('wb') as raw,gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as z,tarfile.open(fileobj=z,mode='w|') as tar:
            for src in files:
                data=src.read_bytes();name=str(src.relative_to(base));info=tarfile.TarInfo(name);info.size=len(data);info.mode=0o644;info.mtime=0;tar.addfile(info,io.BytesIO(data));entries.append(dict(original=str(src.relative_to(ROOT)),archive=str(target.relative_to(OUT)),member=name,bytes=len(data),sha256=sha(data)))
    for name in ['REPORT.zh-CN.md','README.md','commands.jsonl']:
        copy(ROOT/name,OUT/name)
    for folder in ['repro','environment','plots']:
        for src in sorted((ROOT/folder).rglob('*')):
            if src.is_file() and '__pycache__' not in src.parts:copy(src,OUT/src.relative_to(ROOT))
    archive(sorted((ROOT/'logs').glob('*.log')),OUT/'logs/evidence.tar.gz',ROOT/'logs')
    for folder in sorted((ROOT/'raw').iterdir()):
        if not folder.is_dir():continue
        files=[]
        for src in sorted(folder.rglob('*')):
            if not src.is_file():continue
            if src.name in ['runtime-cache.bin','cache.bin']:
                h=hashlib.sha256()
                with src.open('rb') as f:
                    for block in iter(lambda:f.read(8*1024*1024),b''):h.update(block)
                omitted.append(dict(path=str(src.relative_to(ROOT)),bytes=src.stat().st_size,sha256=h.hexdigest(),reason='mutable runtime scratch cache; never copied as measurement evidence'))
            else:files.append(src)
        archive(files,OUT/'raw'/folder.name/'evidence.tar.gz',folder)
        for name in ['requests.csv','summary.json','manifest.json']:
            if (folder/name).exists():copy(folder/name,OUT/'raw'/folder.name/name)
    for src in sorted((ROOT/'raw').iterdir()):
        if not src.is_file():continue
        if src.name in ['all-requests.csv','pressure-all-requests.csv','ctest-LastTest.log']:
            data=src.read_bytes();dst=OUT/'raw'/(src.name+'.gz');dst.parent.mkdir(parents=True,exist_ok=True);dst.write_bytes(gzip.compress(data,mtime=0));entries.append(dict(original=str(src.relative_to(ROOT)),published=str(dst.relative_to(OUT)),compression='gzip',bytes=len(data),sha256=sha(data)))
        else:copy(src,OUT/'raw'/src.name)
    (OUT/'PACKAGING.json').write_text(json.dumps(dict(source_root=str(ROOT),scope='immutable raw files retained locally; archives contain byte-identical files; direct CSV copies intentionally also occur inside evidence archives',files=entries,omitted_runtime_files=omitted,other_exclusions=['source checkout','build products','model weights','publication checkout/transfer/index/receipt','Python __pycache__']),indent=2)+'\n')
    (OUT/'.gitattributes').write_text('* -text\n')
    (OUT/'SHA256SUMS').write_text(''.join(f'{sha(f.read_bytes())}  {f.relative_to(OUT)}\n' for f in sorted(OUT.rglob('*')) if f.is_file() and f.name!='SHA256SUMS'))
    index=CHECKOUT/'docs/validation/README.md';previous=index.read_text();line='| [2026-12-01 并发性能补测](2026-12-01-concurrency-e38d0f9/REPORT.zh-CN.md) | `e38d0f9` | 512 MiB GPU/共享预算，1/4/8/16/32 三路径矩阵及 32/64 压力复核；请求吞吐和完整写回分别报告；同机 RXE / SPDK AIO |\n'
    previous=previous.replace('|---|---|---|\n','|---|---|---|\n'+line);index.write_text(previous)
    subprocess.run(['git','add','-f','docs/validation'],cwd=CHECKOUT,check=True)
    base=subprocess.check_output(['git','rev-parse','HEAD'],cwd=CHECKOUT,text=True).strip();base_tree=subprocess.check_output(['git','rev-parse','HEAD^{tree}'],cwd=CHECKOUT,text=True).strip();tree=subprocess.check_output(['git','write-tree'],cwd=CHECKOUT,text=True).strip()
    paths=subprocess.check_output(['git','diff','--cached','--name-only','-z'],cwd=CHECKOUT).split(b'\0');files=[]
    transfer=ROOT/'publication-transfer';transfer.mkdir()
    chunks=[]
    for path in paths:
        if not path:continue
        name=path.decode();assert name.startswith('docs/validation/');data=(CHECKOUT/name).read_bytes();blob=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()
        try:content=data.decode('utf-8');encoding='utf-8'
        except UnicodeDecodeError:
            import base64
            content=base64.b64encode(data).decode();encoding='base64'
        idx=len(files);files.append(dict(path=name,mode='100644',bytes=len(data),encoding=encoding,blob_sha=blob,chars=len(content)))
        for offset in range(0,len(content),20000):chunks.append(dict(file=idx,offset=offset,content=content[offset:offset+20000]))
    batches=[];current=[];size=0
    for chunk in chunks:
        estimate=len(json.dumps(chunk,ensure_ascii=False).encode())
        if current and size+estimate>65000:batches.append(current);current=[];size=0
        current.append(chunk);size+=estimate
    if current:batches.append(current)
    for i,batch in enumerate(batches):(transfer/f'{i:04d}.json').write_text(json.dumps(batch,ensure_ascii=False))
    manifest=dict(base_commit=base,base_tree=base_tree,expected_tree=tree,files=files,transfer_batches=len(batches),package=str(OUT),package_bytes=sum(f.stat().st_size for f in OUT.rglob('*') if f.is_file()),archived_original_files=len(entries))
    (ROOT/'publication-index.json').write_text(json.dumps(manifest,indent=2)+'\n');print(json.dumps({k:v for k,v in manifest.items() if k!='files'},indent=2))
if __name__=='__main__':main()
