#!/usr/bin/env python3
import csv,datetime,pathlib,subprocess,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
base=pathlib.Path('/sys/class/infiniband/kvfrxe0/ports/1/hw_counters')
names=['sent_pkts','rcvd_pkts','rdma_sends','rdma_recvs','send_err','retry_exceeded_err','completer_retry_err']
with (ROOT/'environment/rxe-gpu-telemetry.csv').open('w') as f:
    w=csv.writer(f);w.writerow(['utc',*names,'gpu_memory_used_mib','gpu_temperature_c','gpu_utilization_percent','gpu_graphics_clock_mhz'])
    for _ in range(1800):
        if (ROOT/'raw/stop-monitor').exists():break
        values=[int((base/name).read_text()) for name in names]
        p=subprocess.run(['nvidia-smi','--query-gpu=memory.used,temperature.gpu,utilization.gpu,clocks.gr','--format=csv,noheader,nounits'],text=True,stdout=subprocess.PIPE)
        gpu=next(csv.reader(p.stdout.splitlines()))
        w.writerow([datetime.datetime.now(datetime.timezone.utc).isoformat(),*values,*[x.strip() for x in gpu]]);f.flush();time.sleep(2)
