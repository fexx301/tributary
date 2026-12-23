#!/usr/bin/env bash
# Two unchanged programs on a one-server virtax, each alone and then on two copies of its machine: XSBench has to print the
# same checksum, and smallpt to write the same picture, byte for byte. Both have to have been merged, not run at home.
cd "$(dirname "$0")" && . ./one-server.sh
cd ..
clang -O2 -Wall -fPIC -shared -o build/tributary.so guest/tributary.c -ldl -lpthread
MARCH=x86-64-v2 ./test/xsbench.sh; MARCH=x86-64-v2 ./test/smallpt.sh
mkdir -p build/lib; for b in XSBench smallpt.bin tributary.so; do ldd build/$b | awk '$3 ~ /^\// {print $3}'; done | sort -u | while read -r l; do cp -L "$l" build/lib/; done; cp -L "$(ldd build/XSBench | awk '$1 ~ /^\// {print $1}')" build/lib/loader
printf 'FROM busybox:1.37-glibc\nCOPY lib /l\nCOPY XSBench smallpt.bin tributary.so /\n' | docker build -q -t localhost:5000/programs:1 -f - build >/dev/null; docker push -q localhost:5000/programs:1
cd work
net=$(vx network create --name programs --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$addr:5000" --username none --password-stdin --json | jq -r .id)
boot=$(vx disk from-image "$addr:5000/programs:1" --credentials "$credential" --json | jq -r .id); vx disk wait "$boot"
machine=$(timeout 90 vx machine create "$boot" --name programs --cpus 2 --memory 1G --net "eth0=$net" --wait --json -- sleep 1000000 | jq -r .id)
in_it() { timeout 200 vx machine exec "$machine" --no-terminal -- env KMP_AFFINITY=disabled OMP_NUM_THREADS=2 "$@" 2>&1; }
with="LD_PRELOAD=/tributary.so LD_BIND_NOW=1 TRIBUTARY=2 TRIBUTARY_SERVICE=$service TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=180"
bad=0
check() { # check NAME WANT GOT OUTPUT
  if [ -n "$2" ] && [ "$2" = "$3" ] && grep -q ': merged' <<<"$4"; then echo "ok   $1: $3, $(grep -o "region.*" <<<"$4" | tail -1)"; else echo "FAIL $1: want [$2] got [$3]"; tail -5 <<<"$4"; bad=1; fi
}
x="LD_LIBRARY_PATH=/l /l/loader /XSBench -t 2 -m event -s small -G nuclide"
sum() { sed -n 's/^Verification checksum: *\(.*\)/\1/p'; }
# shellcheck disable=SC2086
{ alone=$(in_it $x); two=$(in_it $with $x)
  check XSBench "$(sum <<<"$alone")" "$(sum <<<"$two")" "$two"
  p="LD_LIBRARY_PATH=/l /l/loader /smallpt.bin 8"
  in_it $p | tail -c 200 >/dev/null; a=$(in_it sha256sum image.ppm | cut -d' ' -f1); in_it rm image.ppm
  two=$(in_it $with $p | tr '\r' '\n'); check smallpt "$a" "$(in_it sha256sum image.ppm | cut -d' ' -f1)" "$two"; }
# a program that is ended in the middle of a region: its copies find nobody there, and have themselves taken away
count() { echo "$(vx machine list --json | jq '.machines | length') $(vx point list --json | jq '.points | length')"; }
for _ in $(seq 30); do [ "$(count)" = "1 0" ] && break; sleep 1; done; before=$(count)
# shellcheck disable=SC2086
in_it $with $x > /dev/null & for _ in $(seq 60); do [ "$(count)" = "3 1" ] && break; sleep 0.5; done; sleep 2; during=$(count)
vx machine exec "$machine" --no-terminal -- pkill -9 -f XSBench || true; ended=$SECONDS
for _ in $(seq 90); do [ "$(count)" = "1 0" ] && break; sleep 1; done
if [ "$before, $during, $(count)" = "1 0, 3 1, 1 0" ]; then echo "ok   ended in the middle: 2 copies and their point gone $((SECONDS - ended)) s later"; else echo "FAIL ended in the middle: machines and points $before, $during, $(count)"; bad=1; fi
exit $bad
