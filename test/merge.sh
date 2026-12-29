#!/usr/bin/env bash
# The merge without virtax: copies of the process stand in for copies of the machine. The same binaries run with the
# program's own OpenMP alone and with tributary.so before it. Needs clang and libomp-dev.
# max races between threads, so it runs with one a copy. race, equal and max change one number from several copies: they have to be right,
# at home or if one copy got to do it all. clash is so slow that all take part, and has to be refused.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/t
cc=${CC:-clang}
$cc -O2 -Wall -fPIC -shared -static-libgcc -o build/tributary.so guest/tributary.c -ldl -lpthread
! ldd build/tributary.so | grep -q libgcc_s || {
  echo "FAIL the library needs libgcc_s, which the image of a C program may not have"
  exit 1
}
$cc -O2 -w -fPIC -shared -o build/odd.so test/odd/odd.c -ldl # gives some copies other numbers of threads, for apart
for p in test/*.c; do [ $p = test/clock.c ] || $cc -O2 -w -fopenmp "$p" -o "build/t/$(basename "$p" .c)" -lm; done
for p in test/*.cpp; do $cc++ -O2 -w -fopenmp "$p" -o "build/t/$(basename "$p" .cpp)"; done
one() { # one PROGRAM COPIES THREADS
  local p=$1 want got err=build/t/$1.$2.$3 merged home rc=0
  export OMP_NUM_THREADS=$3 TRIBUTARY_WORD=8
  case $p in mandel | ints) TRIBUTARY_WORD=4 ;; esac # 4-byte numbers side by side
  local also=
  [ $p = apart ] && also=:build/odd.so
  want=$(build/t/"$p" 2>/dev/null)
  [ "$p" = max ] && want="max 512 (want 512)" # plain OpenMP may itself race here
  got=$(timeout 20 env LD_PRELOAD=build/tributary.so$also LD_BIND_NOW=1 TRIBUTARY=$2 TRIBUTARY_SERVICE=fork \
    TRIBUTARY_STATS=1 TRIBUTARY_ALWAYS=1 TRIBUTARY_LIMIT=8 build/t/"$p" 2>"$err") \
    || rc=$?
  merged=$(grep -c ': merged' "$err" || true) home=$(grep -c 'ran here' "$err" || true)
  case $p in
    mandel | heap | ints | shorts | strided)
      [ "$merged" = 1 ] || rc=merged
      ;;
    pieces)
      [ "$merged" = 1 ] && [ "$(sed -n 's/^in \([0-9]*\) pieces$/\1/p' "$err")" -gt $((4 * $2 * $3)) ] || rc=pieces
      ;;
    dealt)
      [ "$merged" = 4 ] || rc=merged
      ;;
    apart)
      [ "$merged" = 5 ] || rc=merged
      ;;
    lean)
      [ "$merged" = 2 ] && [ "$(grep -o '[0-9]* bytes sent' "$err" | sort -n | tail -1 | cut -d' ' -f1)" -lt 4000000 ] || rc=sent
      ;;
    nbody)
      [ "$merged" = 20 ] || rc=merged
      ;;
    clash)
      [ "$home" = "$(($2 > 1))" ] || rc=home
      ;;
    sums)
      [ "$merged" = 5 ] || rc=merged
      ;;
    memory | scratch | uneven)
      [ "$merged" = 3 ] || rc=merged
      ;;
    says)
      [ "$merged" = 1 ] && [ "$home" = 2 ] && [ "$(grep -c "^said" "$err")" = 4 ] || rc=said
      ;;
    more)
      [ "$merged" -ge 3 ] && [ "$home" -ge 2 ] || rc=mixed
      ;;
  esac
  if [ "$rc" = 0 ] && [ "$want" = "$got" ]; then
    echo "ok   $p, $2 copies of $3 threads: $merged merged, $home at home"
  else
    echo "FAIL $p, $2 copies of $3 threads ($rc): want [$want] got [$got]"
    tail -4 "$err"
  fi
}
for p in clash apart lean uneven pieces dealt scratch shorts strided mandel nbody heap ints race equal max more sums says memory; do
  for n in 1 2 3 7; do
    for t in 1 4; do
      [ $p$t = max4 ] || one $p $n $t
    done
  done >build/t/$p.out 2>&1 &
done
wait
for n in 2 3; do # without being told to fork always: not until the loop is long, and then nearly each time. It goes by the clock, so a busy server may leave out some
  export OMP_NUM_THREADS=4
  want=$(build/t/worth)
  got=$(LD_PRELOAD=build/tributary.so LD_BIND_NOW=1 TRIBUTARY=$n TRIBUTARY_SERVICE=fork TRIBUTARY_STATS=1 timeout \
    20 build/t/worth 2>build/t/worth.err)
  forks=$(grep -c ': merged' build/t/worth.err || true)
  if [ "$want" = "$got" ] && [ "$forks" -ge 2 ] && [ "$forks" -le 6 ]; then echo "ok   worth, $n copies: 206 rounds, $forks forks"; else
    echo "FAIL worth, $n copies: $forks forks, want [$want] got [$got]"
    tail -4 build/t/worth.err
  fi
done >build/t/worth.out 2>&1
cat build/t/*.out
! grep -q FAIL build/t/*.out
