#!/usr/bin/env bash
# How fast is each server alone? The same program, without Tributary, on every worker at once and twice: servers of one kind are
# not always equally fast, and what several do together has to be held against the fastest. Runs on ctl after speed.sh has built the images.
set -euo pipefail
cd "$(dirname "$0")"
registry=${REGISTRY:-10.20.0.201:5000} architecture=${ARCHITECTURE:-arm64} processors=${PROCESSORS:-4} command=${COMMAND:-/XSBench -t ${PROCESSORS:-4} -m event -s large -G nuclide -l 17000000}
. ./lib.sh
. ~/v/env
net=$(vx network create --name each --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$registry" --username none --password-stdin --name each --json | jq -r .id)
mkdir -p work
: >work/each.txt
workers=$(vx node list --json | jq -r '.. | objects | select(.kind? == "worker") | .name' | sort -u)
declare -A boot # one after another: three at the same moment could not be read once, on virtax 0.1.19
for w in $workers; do
  boot[$w]=$(vx disk from-image "$registry/xsbench:1" --architecture "$architecture" --credentials "$credential" --name "each-$w" --json | jq -r .id)
  vx disk wait "${boot[$w]}" >/dev/null 2>&1
done
for w in $workers; do (
  machine=$(timeout 90 vx machine create "${boot[$w]}" --name "each-$w" --on "$w" --cpus "$processors" \
    --memory "${MEMORY:-4G}" --net "eth0=$net" --wait --json -- sleep 1000000 \
    | jq -r .id)
  for try in 1 2; do
    timeout 300 vx machine exec "$machine" --no-terminal -- sh -c \
      "a=\$(cut -d' ' -f1 /proc/uptime); env KMP_AFFINITY=disabled OMP_NUM_THREADS=$processors HOME=/tmp LD_LIBRARY_PATH=/l /l/loader $command >/tmp/said 2>&1; b=\$(cut -d' ' -f1 /proc/uptime); echo took \$a \$b \$(sed -n 's/^Runtime: *//p' /tmp/said)" 2>&1 \
      | awk -v w="$w" -v try="$try" '
        /^took/ {
          printf "%s try %s: %.2f s from start to end %s\n", w, try, $3 - $2, $4 ? "(its own count: " $4 ")" : ""
        }
      ' >>work/each.txt
  done
  leave "$machine"
) & done
wait
sort work/each.txt
