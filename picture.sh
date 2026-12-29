#!/usr/bin/env bash
# One picture, rendered by an unchanged path tracer on one server and on COPIES (2, or "2 3" for both), by turns: it has to be the same,
# byte for byte.
# Or what COMMAND makes, in the file FILE. Runs on ctl after speed.sh has built the images. The time is taken in the machine, from the
# program's start to its end.
set -euo pipefail
cd "$(dirname "$0")"
registry=${REGISTRY:-10.20.0.201:5000} architecture=${ARCHITECTURE:-arm64} processors=${PROCESSORS:-4} pairs=${PAIRS:-3} modes=${COPIES:-2} command=${COMMAND:-/smallpt.bin ${SAMPLES:-100}} file=${FILE:-image.ppm}
. ./lib.sh
. ~/v/env
net=$(vx network create --name picture --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$registry" --username none --password-stdin --name picture --json | jq -r .id)
boot=$(vx disk from-image "$registry/xsbench:1" --architecture "$architecture" --credentials "$credential" --json | jq -r .id)
vx disk wait "$boot" >/dev/null 2>&1
machine=$(timeout 90 vx machine create "$boot" --name picture --on worker-0 --cpus "$processors" \
  --memory "${MEMORY:-2G}" --net "eth0=$net" --wait --json -- sleep 1000000 \
  | jq -r .id)
trap 'leave "$machine"' EXIT
mkdir -p work
: >work/picture.txt
run() { # run NAME ENVIRONMENT
  local out
  out=$(timeout "${LIMIT:-300}" vx machine exec "$machine" --no-terminal -- sh -c \
    "a=\$(cut -d' ' -f1 /proc/uptime); env KMP_AFFINITY=disabled OMP_NUM_THREADS=$processors $2 HOME=/tmp LD_LIBRARY_PATH=/l /l/loader $command; b=\$(cut -d' ' -f1 /proc/uptime); echo; echo took \$a \$b; sha256sum $file; rm $file" 2>&1 \
    | tr '\r' '\n') \
    || true
  echo "$1 $(awk '/^took/ {printf "%.2f", $3 - $2}' <<<"$out") $(awk '$2 == f {print substr($1, 1, 16)}' f="$file" <<<"$out") $(grep -oE 'region [0-9]+: (merged|ran here).*done [0-9]+ ms' <<<"$out" | sed -E 's/; split.*, done/, done/' | paste -s -d';' - || true)" \
    | tee -a work/picture.txt
}
for _ in $(seq "$pairs"); do
  run alone ""
  for n in $modes; do
    run "$n" "LD_PRELOAD=/tributary.so LD_BIND_NOW=1 TRIBUTARY=$n TRIBUTARY_SERVICE=$service TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=${LIMIT:-300}"
  done
done
awk '
  {
    sums[$3]
    if (NF < 3 || length($3) != 16) bad = 1
    if ($1 == "alone") {
      if (!low || $2 + 0 < low) low = $2 + 0
      next
    }
    if (!/: merged/) home++
    if (!($1 in order)) {order[$1] = ++modes; mode[modes] = $1}
    t[$1, ++n[$1]] = $2 + 0
  }
  END {
    for (s in sums) c++
    same = (c == 1 && !bad)
    ok = (same && !home && modes > 0)
    printf "pictures: %s; one server, fastest %.2f s\n", (same ? "all the same" : "DIFFERENT"), low
    for (m = 1; m <= modes; m++) {
      a = mode[m]
      for (i = 1; i <= n[a]; i++)
        for (j = i + 1; j <= n[a]; j++)
          if (t[a, j] < t[a, i]) {x = t[a, i]; t[a, i] = t[a, j]; t[a, j] = x}
      mid = t[a, int((n[a] + 1) / 2)]
      times = (mid > 0 ? low / mid : 0)
      if (a >= 3 && times < (least ? least : 2) || a == 2 && !least && times < 1.5) ok = 0
      printf "%s servers: median %.2f s, %.2f times as fast\n", a, mid, times
    }
    print (ok ? "PASSED" : "NOT PASSED")
    exit !ok
  }
' least="${LEAST:-}" work/picture.txt
