#!/usr/bin/env python3
import json,pathlib
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
ROOT=pathlib.Path(__file__).resolve().parents[1];OUT=ROOT/'plots';OUT.mkdir(exist_ok=True)
rows=json.loads((ROOT/'raw/performance-summary.json').read_text())
colors={'full':'#626a73','local':'#2876c7','shared':'#c75b28'};names={'full':'Full prefill','local':'GPU prefix hit','shared':'Shared cache hit'}
plt.rcParams.update({'font.size':10,'axes.spines.top':False,'axes.spines.right':False,'figure.facecolor':'white'})
fig,axes=plt.subplots(2,2,figsize=(12,8),layout='constrained')
for i,backend in enumerate(['uring','spdk']):
    for mode in ['full','local','shared']:
        for network,ls in [('tcp','-'),('rdma','--')]:
            points=sorted([r for r in rows if r['backend']==backend and r['mode']==mode and r['network']==network],key=lambda r:r['concurrency'])
            x=[r['concurrency'] for r in points]
            axes[i,0].plot(x,[r['req_s'] for r in points],ls,marker='o',color=colors[mode],lw=1.8)
            axes[i,1].plot(x,[r['ttft_p95_ms']/1000 for r in points],ls,marker='o',color=colors[mode],lw=1.8)
    for j in [0,1]:
        ax=axes[i,j];ax.set_xscale('log',base=2);ax.set_xticks([1,4,8,16,32],[1,4,8,16,32]);ax.set_xlabel('Client concurrency');ax.grid(alpha=.2);ax.set_title(('io_uring' if backend=='uring' else 'SPDK AIO')+(' | Throughput' if j==0 else ' | TTFT P95'));ax.set_ylim(bottom=0)
    axes[i,0].set_ylabel('Completed requests / s');axes[i,1].set_ylabel('Seconds')
handles=[Line2D([0],[0],color=colors[m],lw=2,label=names[m]) for m in names]+[Line2D([0],[0],color='black',ls='-',label='TCP'),Line2D([0],[0],color='black',ls='--',label='RXE RDMA')]
fig.legend(handles=handles,loc='outside lower center',ncols=5,frameon=False);fig.suptitle('Qwen2.5-3B | 513 input / 8 output tokens | GPU KV 512 MiB | max_num_seqs=32')
fig.savefig(OUT/'throughput-latency.png',dpi=170);fig.savefig(OUT/'throughput-latency.svg');plt.close(fig)
fig,ax=plt.subplots(figsize=(9,4.7),layout='constrained')
for backend,color in [('uring','#2876c7'),('spdk','#c75b28')]:
    for network,ls in [('tcp','-'),('rdma','--')]:
        points=sorted([r for r in rows if r['backend']==backend and r['network']==network and r['mode']=='shared'],key=lambda r:r['concurrency'])
        ax.plot([r['concurrency'] for r in points],[100*r['new_write_coverage'] for r in points],ls,marker='o',color=color,label=f'{backend} / {network}')
ax.set_xscale('log',base=2);ax.set_xticks([1,4,8,16,32],[1,4,8,16,32]);ax.set_xlabel('Client concurrency');ax.set_ylabel('New KV payload written / expected (%)');ax.set_ylim(0,105);ax.grid(alpha=.2);ax.legend(frameon=False,ncols=2);ax.set_title('Shared-cache writeback coverage (reads and output correctness checked separately)')
fig.savefig(OUT/'writeback-coverage.png',dpi=170);fig.savefig(OUT/'writeback-coverage.svg');plt.close(fig)
print('Plots written to',OUT)
