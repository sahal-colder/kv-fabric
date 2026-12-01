#!/bin/bash
set -euo pipefail
task_root=/home/wty/kvf-rdma-validation-20261201-1650
exec > "$task_root/logs/rxe-setup.log" 2>&1
set -x
test "$(id -u)" = 0
test ! -e /sys/class/net/kvfrdma0
test ! -e /sys/class/net/kvfrdma1
test ! -e /sys/class/infiniband/kvfrxe0
ip -4 route show | tee "$task_root/environment/routes-before.txt"
if ip -4 route show | grep -q '192\.0\.2\.200/30'; then exit 2; fi
lsmod > "$task_root/environment/modules-before.txt"
rdma link show > "$task_root/environment/rdma-before.txt"
cat /proc/sys/kernel/tainted > "$task_root/environment/kernel-tainted-before.txt"
cleanup() {
  set +e
  rdma link delete kvfrxe0
  ip link delete kvfrdma0
  rdma link show > "$task_root/environment/rdma-after-cleanup.txt"
  ip -brief link > "$task_root/environment/network-after-cleanup.txt"
  cat /proc/sys/kernel/tainted > "$task_root/environment/kernel-tainted-after.txt"
  date -u > "$task_root/raw/cleanup-complete.txt"
}
trap cleanup EXIT INT TERM
modprobe rdma_rxe
modprobe rdma_ucm
modprobe ib_uverbs
ip link add kvfrdma0 type veth peer name kvfrdma1
ip addr add 192.0.2.201/30 dev kvfrdma0
ip addr add 192.0.2.202/30 dev kvfrdma1
ip link set kvfrdma0 up
ip link set kvfrdma1 up
rdma link add kvfrxe0 type rxe netdev kvfrdma0
udevadm settle
rdma -d link show > "$task_root/environment/rdma-ready.txt"
ibv_devinfo > "$task_root/environment/ibv-devinfo.txt"
ip -details link show kvfrdma0 > "$task_root/environment/veth-details.txt"
ls -l /dev/infiniband > "$task_root/environment/rdma-device-nodes.txt"
date -u > "$task_root/raw/rxe-ready.txt"
# Keep this narrowly scoped helper alive only to clean up its own devices.
# It never runs commands read from user-writable files.
for task_tick in $(seq 1 5400); do
  test ! -e "$task_root/raw/request-cleanup" || exit 0
  sleep 2
done
