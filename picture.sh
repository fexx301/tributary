#!/usr/bin/env bash
# One picture, rendered by an unchanged path tracer on one server and on two, by turns: it has to be the same, byte for byte.
# Runs on ctl after speed.sh has built the images. The time is taken in the machine, from the program's start to its end.
set -euo pipefail
cd "$(dirname "$0")"
registry=${REGISTRY:-10.20.0.201:5000} architecture=${ARCHITECTURE:-arm64} processors=${PROCESSORS:-4} samples=${SAMPLES:-100} pairs=${PAIRS:-3}
. ./lib.sh
. ~/v/env
net=$(vx network create --name picture --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$registry" --username none --password-stdin --name picture --json | jq -r .id)
boot=$(vx disk from-image "$registry/xsbench:1" --architecture "$architecture" --credentials "$credential" --json | jq -r .id); vx disk wait "$boot" >/dev/null 2>&1
machine=$(timeout 90 vx machine create "$boot" --name picture --on worker-0 --cpus "$processors" --memory "${MEMORY:-2G}" --net "eth0=$net" --wait --json -- sleep 1000000 | jq -r .id)
mkdir -p work; : > work/picture.txt
run() { # run NAME ENVIRONMENT
  local out; out=$(timeout "${LIMIT:-300}" vx machine exec "$machine" --no-terminal -- sh -c "a=\$(cut -d' ' -f1 /proc/uptime); env KMP_AFFINITY=disabled OMP_NUM_THREADS=$processors $2 LD_LIBRARY_PATH=/l /l/loader /smallpt.bin $samples; b=\$(cut -d' ' -f1 /proc/uptime); echo; echo took \$a \$b; sha256sum image.ppm; rm image.ppm" 2>&1 | tr '\r' '\n') || true
  echo "$1 $(awk '/^took/ {printf "%.2f", $3 - $2}' <<<"$out") $(awk '/image.ppm/ {print substr($1, 1, 16)}' <<<"$out") $(grep -o 'region 0.*' <<<"$out" || true)" | tee -a work/picture.txt
}
for _ in $(seq "$pairs"); do
  run alone ""
  run two "LD_PRELOAD=/tributary.so LD_BIND_NOW=1 TRIBUTARY=2 TRIBUTARY_SERVICE=$service TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=${LIMIT:-300}"
done
awk '{if ($1 == "alone") {if (!low || $2 < low) low = $2} else {t[++n] = $2; if (!/: merged/) home++}; sums[$3]; if (NF < 3 || length($3) != 16) bad = 1} END {for (i = 1; i <= n; i++) for (j = i + 1; j <= n; j++) if (t[j] < t[i]) {x = t[i]; t[i] = t[j]; t[j] = x}
  for (s in sums) c++; m = t[int((n + 1) / 2)]; same = (c == 1 && !bad); ok = (same && !home && m > 0 && low / m >= 1.5)
  printf "pictures: %s; two servers (median %.2f s) are %.2f times as fast as one (its fastest, %.2f s)\n%s\n", (same ? "all the same" : "DIFFERENT"), m, (m > 0 ? low / m : 0), low, (ok ? "PASSED" : "NOT PASSED"); exit !ok}' work/picture.txt
