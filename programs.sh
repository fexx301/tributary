#!/usr/bin/env bash
# Two unchanged programs on a one-server virtax, each alone and then on two copies of its machine: XSBench has to print the
# same checksum, and smallpt to write the same picture, byte for byte. Both have to have been merged, not run at home.
cd "$(dirname "$0")" && . ./one-server.sh
cd ..
clang -O2 -Wall -fPIC -shared -static-libgcc -o build/tributary.so guest/tributary.c -ldl -lpthread
MARCH=x86-64-v2 ./test/xsbench.sh
MARCH=x86-64-v2 ./test/smallpt.sh
clang -O2 -march=x86-64-v2 -fopenmp test/hundred.c -o build/hundred
[ -n "${LOOPS:-}${CHANCE:-}" ] || MARCH=x86-64-v2 ./test/gmic.sh
rm -rf build/chance
mkdir -p build/chance
[ -z "${CHANCE:-}" ] || {
  python3 test/chance.py build/chance 50001 "$CHANCE"
  for p in build/chance/*.c build/chance/*.cpp; do
    c=clang
    [ "${p##*.}" = cpp ] && c=clang++
    $c -O1 -w -march=x86-64-v2 -fopenmp "$p" -o "${p%.*}" -lm -latomic
    rm "$p"
  done
}
mkdir -p build/lib
[ -x build/gmic.bin ] || cp build/hundred build/gmic.bin # loops.sh has no use for it
for b in XSBench smallpt.bin gmic.bin hundred tributary.so $(cd build && ls -d chance/* 2>/dev/null); do
  ldd build/$b | awk '$3 ~ /^\// {print $3}'
done | sort -u | while read -r l; do
  cp -L "$l" build/lib/
done
cp -L "$(ldd build/XSBench | awk '$1 ~ /^\// {print $1}')" build/lib/loader
printf 'FROM busybox:1.37-glibc\nCOPY lib /l\nCOPY XSBench smallpt.bin gmic.bin hundred tributary.so /\nCOPY chance /chance/\n' \
  | docker build -q -t localhost:5000/programs:1 -f - build >/dev/null
docker push -q localhost:5000/programs:1
cd work
net=$(vx network create --name programs --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$addr:5000" --username none --password-stdin --json | jq -r .id)
boot=$(vx disk from-image "$addr:5000/programs:1" --credentials "$credential" --json | jq -r .id)
vx disk wait "$boot"
machine=$(timeout 90 vx machine create "$boot" --name programs --cpus 2 --memory 1G --net "eth0=$net" --wait --json -- sleep 1000000 | jq -r .id)
in_it() { timeout 200 vx machine exec "$machine" --no-terminal -- env OMP_NUM_THREADS=2 "$@" 2>&1; }
with="LD_PRELOAD=/tributary.so LD_BIND_NOW=1 TRIBUTARY=2 TRIBUTARY_SERVICE=$service TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=180"
bad=0
check() { # check NAME WANT GOT OUTPUT
  if [ -n "$2" ] && [ "$2" = "$3" ] \
    && grep -q ': merged' <<<"$4"; then echo "ok   $1: $3, $(grep -o "region [0-9]*: merged.*" <<<"$4" | tail -1)"; else
    echo "FAIL $1: want [$2] got [$3]"
    tail -5 <<<"$4"
    bad=1
  fi
}
if [ -n "${LOOPS:-}" ]; then # loops.sh: many regions in quick turn, each of them merged, and none held up
  # shellcheck disable=SC2086
  {
    h="LD_LIBRARY_PATH=/l /l/loader /hundred $LOOPS"
    alone=$(in_it $h)
    start=$SECONDS
    timeout 500 vx machine exec "$machine" --no-terminal -- env OMP_NUM_THREADS=2 \
      ${with/LIMIT=180/LIMIT=60} ${ALWAYS:+TRIBUTARY_ALWAYS=1} $h >hundred.log 2>&1 \
      || true
  }
  grep -oE "region [0-9]*: (merged|ran here).*" hundred.log | awk '{split($0, p, "done "); print $2, (/: merged/ ? "merged" : "HOME"), p[2] + 0}' \
    | grep -E "merged|HOME" >hundred.txt \
    || true
  awk '
    $3 > most {most = $3; at = $1}
    {sum += $3; home += $2 == "HOME"}
    NR % 10 == 0 {printf "regions %d to %d: %.0f ms each\n", NR - 10, NR - 1, sum / 10; sum = 0}
    END {print NR " regions, " home + 0 " at home, slowest " most " ms, region " at}
  ' hundred.txt
  sudo cat /var/lib/virtax/services/host/tributary/log >service.log
  { grep -v '"right"' service.log || true; } | sort | uniq -c | sort -rn | cut -c1-300 | head -8
  sudo journalctl -u virtax-worker --no-pager -o cat | { grep -E "layers|cannot be frozen|not gone through" || true; } | cut -c1-260 | tail -5
  vx cluster pool
  # left to itself it tries a few iterations, sees that a fork would not pay, and is done in seconds; told to, it forks each time and is never held up
  if [ "$(grep rounds: <<<"$alone")" = "$(grep rounds: hundred.log)" ] \
    && [ "$(grep -c merged hundred.txt || true)" = "$([ -n "${ALWAYS:-}" ] && echo "$LOOPS" || echo 0)" ] \
    && [ $((SECONDS - start)) -lt "$([ -n "${ALWAYS:-}" ] && echo $((LOOPS * 2)) || echo 10)" ]; then
    echo "ok   $LOOPS regions in $((SECONDS - start)) s: $(grep rounds: hundred.log)"
    exit 0
  else
    echo "FAIL $LOOPS regions in $((SECONDS - start)) s: want [$alone] got [$(grep rounds: hundred.log)]"
    tail -3 hundred.log
    exit 1
  fi
fi
# CHANCE=30: so many programs made by chance (test/chance.py), with every loop forced to be shared out, however short
# shellcheck disable=SC2086
if [ -n "${CHANCE:-}" ]; then
  for p in ../build/chance/*; do
    h="LD_LIBRARY_PATH=/l /l/loader /chance/${p##*/}"
    alone=$(in_it $h)
    in_it $with TRIBUTARY_ALWAYS=1 $h >chance.one
    cat chance.one >>chance.log
    [ -n "$alone" ] && [ "$alone" = "$(grep -v '^tributary: ' chance.one)" ] || {
      echo "FAIL ${p##*/}: want [$alone] got [$(grep -v '^tributary: ' chance.one)]"
      bad=1
    }
  done
  [ $bad = 1 ] || echo "ok   $CHANCE programs made by chance: $(grep -c ': merged' chance.log) loops merged, $(grep -c 'ran here' chance.log) at home"
  exit $bad
fi
x="LD_LIBRARY_PATH=/l /l/loader /XSBench -t 2 -m event -s small -G nuclide"
sum() { sed -n 's/^Verification checksum: *\(.*\)/\1/p'; }
# shellcheck disable=SC2086
{
  alone=$(in_it $x)
  two=$(in_it $with $x)
  check XSBench "$(sum <<<"$alone")" "$(sum <<<"$two")" "$two"
  p="LD_LIBRARY_PATH=/l /l/loader /smallpt.bin 8"
  in_it $p | tail -c 200 >/dev/null
  a=$(in_it sha256sum image.ppm | cut -d' ' -f1)
  in_it rm image.ppm
  two=$(in_it $with $p | tr '\r' '\n')
  check smallpt "$a" "$(in_it sha256sum image.ppm | cut -d' ' -f1)" "$two"
}
# a photograph's noise taken away by G'MIC, on a picture it makes itself: no two loops of it are alike, and one takes nearly all the time
# shellcheck disable=SC2086
{
  g="HOME=/tmp LD_LIBRARY_PATH=/l /l/loader /gmic.bin"
  in_it $g 900,600,1,3 rand 0,255 blur 12 normalize 0,255 round o noisy.png >/dev/null
  in_it $g noisy.png denoise 25,25,7,11,1,0 round o clean.png >/dev/null
  a=$(in_it sha256sum clean.png | cut -d' ' -f1)
  in_it rm clean.png
  two=$(in_it $with $g noisy.png denoise 25,25,7,11,1,0 round o clean.png | tr '\r' '\n')
  grep -oE "region [0-9]*: (merged|ran here|from now).*" <<<"$two" | cut -c1-150
  check "G'MIC" "$a" "$(in_it sha256sum clean.png | cut -d' ' -f1)" "$two"
}
# beside something that writes all the while: virtax finds at once that in a copy nobody reads that, and ends all that `vx machine exec` began there.
# Begun by it itself, and by a shell
# shellcheck disable=SC2086
{
  h="LD_LIBRARY_PATH=/l /l/loader /hundred 5"
  alone=$(in_it $h)
  for by in "exec env" env; do
    two=$(in_it sh -c "while kill -0 \$\$; do echo .; usleep 5000; done & $by $with TRIBUTARY_ALWAYS=1 $h; exit")
    check "beside a writer, by $by" "$(grep rounds: <<<"$alone"), 5 merged" \
      "$(grep rounds: <<<"$two"), $(grep -c ': merged' <<<"$two") merged" "$(grep -v '^\.$' <<<"$two")"
  done
}
# a program that is ended in the middle of a region: its copies find nobody there, and have themselves taken away
count() { echo "$(vx machine list --json | jq '.machines | length') $(vx point list --json | jq '.points | length')"; }
for _ in $(seq 30); do
  [ "$(count)" = "1 0" ] && break
  sleep 1
done
before=$(count)
# shellcheck disable=SC2086
in_it $with $x >/dev/null &
for _ in $(seq 60); do
  [ "$(count)" = "3 1" ] && break
  sleep 0.5
done
sleep 2
during=$(count)
vx machine exec "$machine" --no-terminal -- pkill -9 -f XSBench || true
ended=$SECONDS
for _ in $(seq 90); do
  [ "$(count)" = "1 0" ] && break
  sleep 1
done
if [ "$before, $during, $(count)" \
  = "1 0, 3 1, 1 0" ]; then echo "ok   ended in the middle: 2 copies and their point gone $((SECONDS - ended)) s later"; else
  echo "FAIL ended in the middle: machines and points $before, $during, $(count)"
  bad=1
fi
exit $bad
