#!/usr/bin/env bash
# The power of worker-1 is cut while a program's copy works there. Runs on ctl after speed.sh has built the images.
# The pass rule: the same checksum as without the cut, merged and not run at home, and the original never restarted.
set -euo pipefail
cd "$(dirname "$0")"
registry=${REGISTRY:-10.20.0.201:5000} architecture=${ARCHITECTURE:-arm64} processors=${PROCESSORS:-4} lookups=${LOOKUPS:-17000000} after=${AFTER:-6}
. ./lib.sh
. ~/v/env
net=$(vx network create --name crash --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$registry" --username none --password-stdin --name crash --json | jq -r .id)
boot=$(vx disk from-image "$registry/xsbench:1" --architecture "$architecture" --credentials "$credential" --json | jq -r .id)
vx disk wait "$boot" >/dev/null 2>&1
machine=$(timeout 90 vx machine create "$boot" --name program --on worker-0 --cpus "$processors" \
  --memory "${MEMORY:-2G}" --net "eth0=$net" --wait --json -- sleep 1000000 \
  | jq -r .id)
trap 'leave "$machine"' EXIT
# with COMMAND, what makes FILE runs in place of XSBench, and is told in XSBench's words
bench() {
  if [ -n "${COMMAND:-}" ]; then
    timeout "${LIMIT:-300}" vx machine exec "$machine" --no-terminal -- sh -c \
      "a=\$(cut -d' ' -f1 /proc/uptime); env KMP_AFFINITY=disabled OMP_NUM_THREADS=$processors $* HOME=/tmp LD_LIBRARY_PATH=/l /l/loader $COMMAND; b=\$(cut -d' ' -f1 /proc/uptime); echo; echo took \$a \$b; sha256sum $FILE; rm $FILE" 2>&1 \
      | tr '\r' '\n' \
      | awk '/tributary/; /^took/ {printf "Runtime: %.2f seconds\n", $3 - $2}; $2 == f {print "Verification checksum: " $1}' f="$FILE"
    return
  fi
  timeout "${LIMIT:-300}" vx machine exec "$machine" --no-terminal -- env KMP_AFFINITY=disabled "$@" \
    LD_LIBRARY_PATH=/l /l/loader /XSBench -t "$processors" -m event -s "${SIZE:-large}" -G nuclide -l "$lookups" 2>&1 \
    | grep -E 'tributary|Runtime|checksum' \
    || true
}
mkdir -p work
up() { vx machine exec "$machine" --no-terminal -- cat /proc/uptime | cut -d. -f1; }
echo "== without a cut"
bench | tee work/crash-alone.txt
before=$(up)
start=$SECONDS
echo "== power of worker-1 cut $after s after its copy runs"
bench LD_PRELOAD=/tributary.so LD_BIND_NOW=1 "TRIBUTARY=${COPIES:-2}" "TRIBUTARY_SERVICE=$service" TRIBUTARY_STATS=1 \
  "TRIBUTARY_LIMIT=${LIMIT:-300}" >work/crash-cut.txt &
run=$!
for _ in $(seq 120); do
  vx machine list --json | jq -e '.machines[] | select((.name | test("-copy-")) and .on == "worker-1" and .phase == "running")' >/dev/null && break
  sleep 0.5
done
sleep "$after"
vx machine list | cut -c1-120
ssh -n -o ConnectTimeout=5 "ubuntu@${SECOND:-10.20.0.203}" 'sudo sh -c "echo 1 > /proc/sys/kernel/sysrq; echo b > /proc/sysrq-trigger"' >/dev/null 2>&1 \
  || true
echo "cut at $((SECONDS - start)) s"
wait $run
cat work/crash-cut.txt
sum() { sed -n 's/^Verification checksum: *\([0-9a-f]*\).*/\1/p' "$1"; }
after_all=$(up)
ssh -n "ubuntu@${FIRST:-10.20.0.202}" 'sudo tail -4 /var/lib/virtax/services/host/tributary/log' | grep -E '"again"|"left"|"right"' | cut -c1-700 \
  | tee work/crash-service.jsonl
[ "$(sum work/crash-alone.txt)" = "$(sum work/crash-cut.txt)" ] && grep -q 'started again' work/crash-cut.txt \
  && grep -q ': merged' work/crash-cut.txt \
  && [ "$after_all" -gt "$before" ] \
  && echo PASSED \
  || {
    echo "NOT PASSED"
    exit 1
  }
