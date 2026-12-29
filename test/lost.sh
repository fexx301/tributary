#!/usr/bin/env bash
# Copies that die, freeze or come back in the middle of their work. Copies of the process stand in for the machine, as in
# merge.sh. XSBench must print the checksum it prints alone (and end as it does: with 1, for a size that is not its own), and the region
# must have been merged, not run at home.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/t
cc=${CC:-clang}
$cc -O2 -Wall -fPIC -shared -static-libgcc -o build/tributary.so guest/tributary.c -ldl -lpthread
[ -x build/XSBench ] || ./test/xsbench.sh
work="build/XSBench -t 2 -m event -s small -G nuclide -l ${LOOKUPS:-3000000}"
sum() { sed -n 's/^Verification checksum: *\([0-9]*\).*/\1/p' "$1"; }
usual=0
$work >build/t/alone || usual=$?
want=$(sum build/t/alone)
one() { # one NAME RESTARTS SCRIPT: SCRIPT runs with p, the original, once its two copies are at work
  local name=$1 restarts=$2 out=build/t/lost.$1 p rc=0
  shift 2
  LD_PRELOAD=build/tributary.so LD_BIND_NOW=1 TRIBUTARY=2 TRIBUTARY_SERVICE=fork TRIBUTARY_STATS=1 TRIBUTARY_ALWAYS=1 TRIBUTARY_LIMIT=50 TRIBUTARY_LOST=1500 $work >"$out" 2>&1 &
  p=$!
  for _ in $(seq 50); do
    [ "$(pgrep -c -P $p || true)" = 2 ] && break
    sleep 0.05
  done
  sleep 0.5
  eval "$1"
  wait $p || rc=$?
  local got again
  got=$(sum "$out")
  again=$(grep -c 'started again' "$out" || true)
  if [ $rc = $usual ] && [ "$got" = "$want" ] && [ "$again" = "$restarts" ] && grep -q ': merged' "$out"; then
    echo "ok   $name: $again started again, checksum $got, $(grep -o 'done [0-9]* ms' "$out")"
  else
    echo "FAIL $name: rc $rc, checksum $got (want $want), $again started again (want $restarts)"
    grep tributary "$out" | tail -5
  fi
}
copy() { pgrep -P "$p" | sed -n "$1p"; }
{
  one none 0 ':' &
  one killed 1 'kill -9 $(copy 1)' &
  one both 2 'kill -9 $(copy 1) $(copy 2)' &
  wait
  one twice 2 'kill -9 $(copy 2); sleep 1.5; kill -9 $(pgrep -n -P $p)' & # the second is the one that took its place
  one frozen 1 'f=$(copy 1); kill -STOP $f; (sleep 25; kill -9 $f) >/dev/null 2>&1 &' &
  one revived 1 'f=$(copy 1); kill -STOP $f; sleep 2.5; kill -CONT $f' &
  wait
} | tee build/t/lost.out
# A program that virtax starts itself goes on in a child from its start (step_aside), and nobody may notice: neither by how it ends, nor by
# what signals do
cat >build/t/aside.sh <<'P'
trap "echo it came; exit 3" TERM; echo ready; while :; do sleep 0.1; done
P
aside() { # aside NAME WANT SIGNAL COMMAND...: SIGNAL is sent with f, the process that was started and leads its session
  local name=$1 want=$2 send=$3 said=build/t/aside.said f got rc=0
  shift 3
  : >$said
  LD_PRELOAD=build/tributary.so LD_BIND_NOW=1 TRIBUTARY=2 TRIBUTARY_SERVICE=127.0.0.1 setsid "$@" >$said 2>&1 </dev/null &
  f=$!
  if [ -n "$send" ]; then
    for _ in $(seq 60); do
      grep -q ready $said && break
      sleep 0.05
    done
    eval "$send"
  fi
  wait $f 2>/dev/null || rc=$?
  got="ends with $rc$(grep -o 'it came' $said | sed 's/^/, /' || true)"
  sleep 0.3
  got="$got, $(pgrep -fc aside.sh || true) left"
  if [ "$got" = "$want" ]; then echo "ok   aside, $name: $got"; else echo "FAIL aside, $name: want [$want] got [$got]"; fi
}
{
  aside "an exit code" "ends with 7, 0 left" "" bash -c "exit 7"
  aside "a crash" "ends with 139, 0 left" "" bash -c 'kill -SEGV $$'
  aside "a signal to the first alone" "ends with 3, it came, 0 left" 'kill -TERM $f' bash build/t/aside.sh
  aside "a signal to all" "ends with 3, it came, 0 left" 'kill -TERM -- -$f' bash build/t/aside.sh
  aside "the first one killed" "ends with 137, 0 left" 'kill -KILL $f' bash build/t/aside.sh
} | tee -a build/t/lost.out
# As its machine is copied it is out of the group that virtax ends, since in a copy virtax may do so at once. Nobody answers here, so that
# lasts for the whole LIMIT. One after the other: both listen for copies at the same port
$cc -O2 -fopenmp test/clash.c -o build/clash
copied() { # copied NAME WANT LIMIT SIGNALS COMMAND: SIGNALS are sent to f and its group, a second after p, its child, has asked for copies
  local name=$1 want=$2 send=$4 command=$5 f p got rc=0
  export with="LD_PRELOAD=build/tributary.so LD_BIND_NOW=1 TRIBUTARY=2 TRIBUTARY_ALWAYS=1 TRIBUTARY_LIMIT=$3 TRIBUTARY_SERVICE=127.0.0.1"
  setsid sh -c "$command" >/dev/null 2>&1 </dev/null &
  f=$!
  sleep 1
  p=$(pgrep -P $f)
  eval "$send"
  sleep 0.5
  got=$(kill -0 $p 2>/dev/null && echo lives || echo gone)
  wait $f 2>/dev/null || rc=$?
  sleep 3
  got="$got, then $(kill -0 $p 2>/dev/null && echo lives || echo gone), ends with $rc"
  if [ "$got" = "$want" ]; then echo "ok   copied, $name: $got"; else echo "FAIL copied, $name: want [$want] got [$got]"; fi
}
{
  copied "a signal to all" "lives, then gone, ends with 143" 3 'kill -TERM -- -$f' 'exec env $with build/clash 4'
  copied "ended by virtax" "lives, then gone, ends with 137" 6 'kill -TERM -- -$f; sleep 3; kill -KILL -- -$f' 'exec env $with build/clash 4'
  copied "ended by virtax, begun by a shell" "lives, then lives, ends with 143" 6 'kill -TERM -- -$f' 'env $with build/clash 4; exit $?'
} | tee -a build/t/lost.out
# Loops that take longer than LIMIT are not given up while their copies get on, or while they take no longer than they should
$cc -O2 -fopenmp test/patient.c -o build/t/patient
want=$(OMP_NUM_THREADS=2 build/t/patient)
patient() { # patient NAME MERGED ENVIRONMENT
  local got err=build/t/patient.err
  got=$(env LD_PRELOAD=build/tributary.so LD_BIND_NOW=1 OMP_NUM_THREADS=1 TRIBUTARY=2 TRIBUTARY_SERVICE=fork \
    TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=1 "$3" build/t/patient 2>$err)
  got="$got, $(grep -c ': merged' $err || true) merged, $(grep -c 'in time' $err || true) given up"
  if [ "$got" = "$want, $2" ]; then echo "ok   patient, $1: $got"; else echo "FAIL patient, $1: want [$want, $2] got [$got]"; fi
}
{
  patient "it knows how long they take" "2 merged, 0 given up" A=1
  patient "it goes by what the copies say" "1 merged, 1 given up" TRIBUTARY_ALWAYS=1
} | tee -a build/t/lost.out
[ "$(grep -c '^ok' build/t/lost.out)" = 16 ]
