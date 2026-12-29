#!/usr/bin/env bash
# The power of the program's own server is cut while its copies work. Runs on ctl after speed.sh has built the images.
# The pass rule: the program goes on in one new machine, merges, and prints the checksum it prints alone; and when the server is
# back, the old machine does not begin again.
set -euo pipefail
cd "$(dirname "$0")"
registry=${REGISTRY:-10.20.0.201:5000} architecture=${ARCHITECTURE:-arm64} processors=${PROCESSORS:-4} lookups=${LOOKUPS:-17000000} after=${AFTER:-6} image=${IMAGE:-xsbench:1}
. ./lib.sh
. ~/v/env
program=${COMMAND:-/XSBench -t $processors -m event -s ${SIZE:-large} -G nuclide -l $lookups}
file=${FILE:-}
net=$(vx network create --name heir --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$registry" --username none --password-stdin --name heir --json | jq -r .id)
boot=$(vx disk from-image "$registry/$image" --architecture "$architecture" --credentials "$credential" --json | jq -r .id)
vx disk wait "$boot" >/dev/null 2>&1
second=$(vx disk copy "$boot" --json | jq -r .id)
vx disk wait "$second" >/dev/null 2>&1
start() { # start NAME DISK ENVIRONMENT: the program as the machine's own command, so that what it says stays with the machine
  timeout 90 vx machine create "$2" --name "$1" --on worker-0 --cpus "$processors" --memory "${MEMORY:-2G}" \
    --net "eth0=$net" --wait --json -- /bin/sh \
    -c "cd /tmp; a=\$(cut -d' ' -f1 /proc/uptime); env KMP_AFFINITY=disabled OMP_NUM_THREADS=$processors HOME=/tmp $3 LD_LIBRARY_PATH=/l /l/loader $program 2>&1; echo; echo took \$a \$(cut -d' ' -f1 /proc/uptime); ${file:+sha256sum $file;} echo ENDED; sleep 1000000" \
    | jq -r .id
}
said() { timeout 10 vx machine logs "$1" 2>/dev/null | tr '\r' '\n' || true; }
ended() {
  for _ in $(seq "${LIMIT:-300}"); do
    said "$1" | grep -q ENDED && return
    sleep 1
  done
  return 1
}
sum() { if [ -n "$file" ]; then grep -aoE '^[0-9a-f]{64}' | tail -1; else sed -n 's/.*Verification checksum: *\([0-9]*\).*/\1/p' | tail -1; fi; }
mkdir -p work
want=${WANT:-}
if [ -z "$want" ]; then
  echo "== without a cut"
  alone=$(start alone "$boot" "")
  ended "$alone"
  said "$alone" >work/heir-alone.txt
  want=$(sum <work/heir-alone.txt)
  grep -E "^took" work/heir-alone.txt | awk '{printf "%.1f s, ", $3 - $2}'
  echo "checksum $want"
  vx machine stop "$alone" --force --wait >/dev/null 2>&1
  vx machine remove "$alone" --disks all >/dev/null 2>&1
fi
echo "== the power of its own server is cut $after s after a copy runs elsewhere"
from=$(date +%s.%N)
at() { printf '%6.1f s  ' "$(echo "$(date +%s.%N) - $from" | bc)"; }
old=$(start program "$second" \
  "LD_PRELOAD=/tributary.so LD_BIND_NOW=1 TRIBUTARY=${COPIES:-2} TRIBUTARY_SERVICE=$service TRIBUTARY_HEIR=1 TRIBUTARY_ALWAYS=1 TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=${LIMIT:-300}")
trap 'leave "$old" ${heir:+"$heir"}' EXIT
at
echo "the program runs in $old"
copy=
for _ in $(seq 100); do
  vx machine list --json | jq -e '.machines[] | select((.name | test("-copy-")) and .on != "worker-0" and .phase == "running")' >/dev/null && {
    copy=1
    break
  }
  sleep 0.3
done
[ -n "$copy" ] || {
  said "$old" | grep tributary
  echo "NOT PASSED: no copy ran elsewhere, so nothing was tested"
  exit 1
}
at
echo "a copy runs elsewhere"
sleep "$after"
server="ubuntu@${FIRST:-10.20.0.202}"
up() { timeout 6 ssh -n -o ConnectTimeout=3 "$server" cat /proc/sys/kernel/random/boot_id 2>/dev/null; }
boot_id=$(up)
timeout 8 ssh -n -o ConnectTimeout=3 -o ServerAliveInterval=1 -o \
  ServerAliveCountMax=1 "$server" 'sudo sh -c "echo 1 > /proc/sys/kernel/sysrq; echo b > /proc/sysrq-trigger"' >/dev/null 2>&1 \
  || true
[ "$(up)" != "$boot_id" ] || {
  echo "NOT PASSED: the server did not lose its power, so nothing was tested"
  exit 1
}
at
echo "power cut"
dead= heir=
for _ in $(seq 400); do
  [ -n "$dead" ] || { vx node list | grep -q '^worker-0 .* dead ' && {
    dead=1
    at
    echo "virtax calls the server dead"
  }; }
  heir=$(vx machine list --json | jq -r '.machines[] | select(.name | test("-heir-[0-9]+-of-")) | .id' | head -1)
  [ -n "$heir" ] && break
  sleep 0.3
done
[ -n "$heir" ] || {
  echo "NOT PASSED: nobody took its place"
  exit 1
}
at
echo "it goes on in $heir"
ended "$heir" || true
at
echo "ended"
said "$heir" >work/heir-said.txt
grep -E "tributary|^took" work/heir-said.txt | tail -5 | cut -c1-200
for _ in $(seq 60); do
  [ "$(vx node list | grep -c ' alive ')" -ge "${WORKERS:-2}" ] && break
  sleep 2
done
sleep 40
at
echo "the server is back"
vx machine list | cut -c1-150 | tee work/heir-machines.txt
got=$(sum <work/heir-said.txt)
heirs=$(vx machine list --json | jq '[.machines[] | select(.name | test("-heir-[0-9]+-of-"))] | length')
phase=$(vx machine get "$old" --json | jq -r .phase)
left=$(vx machine list --json | jq '[.machines[] | select(.name | test("-copy-"))] | length')
echo "checksum $got (alone $want), $heirs new original, the old one is $phase, $left copies left"
[ -n "$want" ] && [ "$got" = "$want" ] && [ "$heirs" = 1 ] && [ "$phase" != running ] && [ "$left" = 0 ] && grep -q ': merged' work/heir-said.txt \
  && echo PASSED \
  || {
    echo "NOT PASSED"
    exit 1
  }
