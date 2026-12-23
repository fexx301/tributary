#!/usr/bin/env bash
# Is one program on two servers faster than on one? Runs on ctl of a cluster of two workers that virtax-install made.
# One machine with all of a worker's processors runs an unchanged XSBench, by turns alone and on two copies of itself, one on
# each worker. The time is the one XSBench prints: the whole parallel region, so with Tributary the capture, the copies'
# start, their work, sending it back and the merge are all in it.
#   REGISTRY FIRST(worker-0's address) ARCHITECTURE PROCESSORS LOOKUPS PAIRS
set -euo pipefail
cd "$(dirname "$0")"
version=${VIRTAX_VERSION:-0.1.19} registry=${REGISTRY:-10.20.0.201:5000} first=${FIRST:-10.20.0.202} architecture=${ARCHITECTURE:-arm64}
processors=${PROCESSORS:-4} lookups=${LOOKUPS:-17000000} pairs=${PAIRS:-3} size=${SIZE:-large}
. ./lib.sh
. ~/v/env
ask() { ssh -n "ubuntu@$first" "$@"; }

if [ -z "${KEEP:-}" ]; then
  echo "== images"
  images "$registry"
  clang -O2 -Wall -fPIC -shared -o build/tributary.so guest/tributary.c -ldl -lpthread
  MARCH=${MARCH:-native} ./test/xsbench.sh
  mkdir -p build/lib; for l in $(ldd build/XSBench | awk '$3 ~ /^\// {print $3}'); do cp -L "$l" build/lib/; done; cp -L "$(ldd build/XSBench | awk '$1 ~ /^\// {print $1}')" build/lib/loader
  printf 'FROM busybox:1.37-glibc\nCOPY lib /l\nCOPY XSBench tributary.so /\n' | sudo docker build -q -t "$registry/xsbench:1" -f - build >/dev/null; sudo docker push -q "$registry/xsbench:1"
  echo "== the host service"
  grep -q host_services ~/v/cluster.toml || service_toml "$registry" "$VIRTAX_API" >> ~/v/cluster.toml
  (cd ~/v && ./virtax-install up cluster.toml > install-2.log 2>&1) || { tail -30 ~/v/install-2.log; exit 1; }
  for _ in $(seq 60); do ask "curl -s -m 2 -o /dev/null http://$service/" && break; sleep 1; done
fi
net=$(vx network create --name speed --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$registry" --username none --password-stdin --name speed --json | jq -r .id)
boot=$(vx disk from-image "$registry/xsbench:1" --architecture "$architecture" --credentials "$credential" --json | jq -r .id); vx disk wait "$boot"
machine=$(timeout 90 vx machine create "$boot" --name program --on worker-0 --cpus "$processors" --memory "${MEMORY:-2G}" --net "eth0=$net" --wait --json -- sleep 1000000 | jq -r .id)
mkdir -p work; : > work/speed.txt
# libomp 21 stops at an assertion in kmp_affinity.cpp as it reads the processors of an x86-64 virtax machine, so it pins no
# threads, in either mode
run() { # run NAME ENVIRONMENT...
  local name=$1 out; shift
  out=$(timeout "${LIMIT:-600}" vx machine exec "$machine" --no-terminal -- env "$@" LD_LIBRARY_PATH=/l /l/loader /XSBench -t "$processors" -m event -s "$size" -G nuclide -l "$lookups" 2>&1) || true
  echo "$name $(sed -n 's/^Runtime: *\([0-9.]*\).*/\1/p' <<<"$out") $(sed -n 's/^Verification checksum: *\([0-9]*\).*/\1/p' <<<"$out") $(grep -o 'region 0.*' <<<"$out" || true)" | tee -a work/speed.txt
  grep -q Runtime <<<"$out" || { tail -5 <<<"$out"; ask "sudo tail -5 /var/lib/virtax/services/host/tributary/log" | cut -c1-600; }
}
for _ in $(seq "$pairs"); do
  run alone KMP_AFFINITY=disabled
  run two KMP_AFFINITY=disabled LD_PRELOAD=/tributary.so LD_BIND_NOW=1 TRIBUTARY=2 TRIBUTARY_SERVICE=$service TRIBUTARY_STATS=1 "TRIBUTARY_LIMIT=${LIMIT:-600}"
  for _ in $(seq 40); do [ "$(vx machine list --json | jq '.machines | length')" = 1 ] && break; sleep 0.5; done
done
ask "sudo cat /var/lib/virtax/services/host/tributary/log" | grep '"right"' | tail -n "$pairs" | jq -c '{round, steps, copies: [.copies[] | {copy, host, back, merged}]}' | tee work/speed-regions.jsonl
awk '{t[$1]=t[$1]" "$2; sums[$3]=1} END {for (n in t) {k=split(t[n],v," "); for(i=1;i<=k;i++) for(j=i+1;j<=k;j++) if (v[j]+0<v[i]+0) {x=v[i];v[i]=v[j];v[j]=x}; m[n]=v[int((k+1)/2)]; print n, "median", m[n], "s of" t[n]}
  c=0; for (s in sums) c++; print "checksums:", c==1 ? "all the same" : "DIFFERENT"; split(t["alone"],v," "); low=v[1]; for (i in v) if (v[i]+0<low+0) low=v[i]; if (m["two"]>0) printf "two servers (median) are %.2f times as fast as one (its fastest, %s s)\n", low/m["two"], low}' work/speed.txt | tee work/speed-summary.txt
