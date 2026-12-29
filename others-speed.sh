#!/usr/bin/env bash
# The twelve programs of docs/others.md on real servers: one machine with all of a worker's processors runs each by turns alone and on COPIES
# copies of itself, each on a worker of its own. Runs on ctl after speed.sh has put the host service there, and test/others.sh has built them.
# The time is the whole program's, from its start to its end, with all that it does on one thread. SIZES is a file of lines "NAME PAIRS L",
# L as in test/others-what.sh.
set -euo pipefail
cd "$(dirname "$0")"
registry=${REGISTRY:-10.20.0.201:5000} architecture=${ARCHITECTURE:-arm64} processors=${PROCESSORS:-4} modes=${COPIES:-2 3} out=${OUT:-work/others}
. ./lib.sh
. ~/v/env
mkdir -p "$out" build/others/image/o/minibude/data build/others/image/o/llama2c build/others/image/o/fasttree build/others/image/l
i=build/others/image
if [ -z "${KEEP:-}" ]; then
  cp -r build/others/bin $i/o/
  cp -r build/others/minibude/data/bm2 $i/o/minibude/data/
  cp build/others/llama2c/{stories15M.bin,tokenizer.bin} $i/o/llama2c/
  cp -r build/others/fasttree/16S500 $i/o/fasttree/
  [ -f build/others/picture.pgm ] \
    || awk '
      BEGIN {
        print "P2\n458 502\n255"
        for (i = 0; i < 502; i++) for (j = 0; j < 458; j++) print int(127 + 60 * sin(i / 19) * cos(j / 23) + (i * 7919 + j * 104729) % 61)
      }
    ' >build/others/picture.pgm
  cp build/others/picture.pgm $i/o/
  cp test/others-what.sh $i/o/what.sh
  cp test/others-go.sh $i/o/go
  cp build/tributary.so $i/
  for b in $i/o/bin/[!c]* $i/o/bin/comd $i/tributary.so; do
    ldd "$b" | awk '$3 ~ /^\// {print $3}'
  done | sort -u | while read -r l; do
    cp -L "$l" $i/l/
  done
  cp -L "$(ldd $i/o/bin/stream | awk '$1 ~ /^\// {print $1}')" $i/l/loader
  printf 'FROM busybox:1.37-glibc\nCOPY . /\n' | sudo docker build -q -t "$registry/others:1" -f - $i >/dev/null
  sudo docker push -q "$registry/others:1"
fi
net=$(vx network create --name others --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$registry" --username none --password-stdin --name others --json | jq -r .id)
boot=$(vx disk from-image "$registry/others:1" --architecture "$architecture" --credentials "$credential" --json | jq -r .id)
vx disk wait "$boot" >/dev/null 2>&1
machine=$(timeout 90 vx machine create "$boot" --name others --on worker-0 --cpus "$processors" --memory "${MEMORY:-4G}" \
  --net "eth0=$net" --wait --json -- sleep 1000000 \
  | jq -r .id)
trap 'leave "$machine"' EXIT
: >"$out/times.txt"
run() { # run NAME MODE THREADS L ENVIRONMENT...
  local n=$1 mode=$2 t=$3 l=$4 log
  shift 4
  log=$out/$n-$mode-$(date +%H%M%S).log
  timeout "${LIMIT:-300}" vx machine exec "$machine" --no-terminal -- env L="$l" DECK=bm2 CELLS=80 \
    "LIBRARY=$([[ $mode = alone* ]] || echo /tributary.so)" sh /o/go "$n" "$t" "$@" 2>&1 \
    | tr '\r' '\n' >"$log" \
    || true
  echo "$n $mode $(awk '/^took/ {printf "%.2f %s %s", $3 - $2, $5, $4}' "$log") $(grep -c '^tributary .*: merged' "$log" || true) $(grep -c '^tributary .*ran here' "$log" || true)" \
    | tee -a "$out/times.txt"
  for _ in $(seq 40); do
    [ "$(vx machine list --json | jq '.machines | length')" = 1 ] && break
    sleep 0.5
  done
}
echo "program mode seconds answer exit merged ran-here"
while read -r n pairs l <&3; do
  [ -n "$n" ] || continue
  for _ in $(seq "$pairs"); do
    run "$n" alone "$processors" "$l" A=1
    for c in $modes; do
      run "$n" "$c" "$processors" "$l" LD_BIND_NOW=1 "TRIBUTARY=$c" "TRIBUTARY_SERVICE=$service" TRIBUTARY_STATS=1 "TRIBUTARY_LIMIT=${LIMIT:-300}"
    done
  done
  # some add up in another order with other threads: then the answer has to be one of the program's own, alone, with as many threads as all
  # copies have
  for c in $modes; do for a in $(awk -v n="$n" -v c="$c" '$1 == n && $2 == c {print $4}' "$out/times.txt" | sort -u); do for k in 1 2; do
    awk -v n="$n" -v a="$a" '$1 == n && $2 ~ /^alone/ && $4 == a {f = 1} END {exit !f}' "$out/times.txt" && break
    run "$n" "alone-$((processors * c))-threads" $((processors * c)) "$l" A=1
  done; done; done
done 3<"${SIZES:?a file of lines NAME PAIRS L}"
awk '
  {
    if ($2 ~ /^alone/) own[$1, $4]
    if (!($1 in at)) {at[$1] = ++count; name[count] = $1}
    if ($5 != ($1 == "rsbench" ? 1 : 0)) bad[$1] = 1
    if ($2 == "alone") {
      if (!($1 in low) || $3 < low[$1]) low[$1] = $3
    } else if ($2 !~ /^alone/) {
      if (!(($1, $2) in best) || $3 < best[$1, $2]) best[$1, $2] = $3
      merged[$1] += $6
      got[$1] = got[$1] " " $4
      if (!($2 in m)) {m[$2]; order[++ms] = $2}
    }
  }
  END {
    for (i = 1; i <= count; i++) {
      n = name[i]
      k = split(got[n], g, " ")
      for (j = 1; j <= k; j++) if (!((n, g[j]) in own)) bad[n] = 1
      line = sprintf("%-5s %-14s alone %7.2f s", (n in bad) ? "WRONG" : "ok", n, low[n])
      for (j = 1; j <= ms; j++)
        if ((n, order[j]) in best)
          line = line sprintf(", on %s %7.2f s%s", order[j], best[n, order[j]],
            merged[n] ? sprintf(" (%.2f x)", low[n] / best[n, order[j]]) : "")
      print line (merged[n] ? ", " merged[n] " regions merged" : ", stayed at home: any difference is chance")
      wrong += (n in bad)
    }
    exit wrong > 0
  }
' "$out/times.txt" \
  | tee "$out/summary.txt"
