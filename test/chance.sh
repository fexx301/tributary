#!/usr/bin/env bash
# chance.sh COUNT FIRST: programs made by chance (chance.py), each on 2, 3 and 5 copies of its process with every loop forced. Each has to
# print what it
# prints without tributary.so. With many more than 200 at once the connections of all these copies use up what the kernel keeps of closed ones.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf build/r
mkdir -p build/r
export cc=${CC:-clang} OMP_NUM_THREADS=3
$cc -O2 -Wall -fPIC -shared -static-libgcc -o build/tributary.so guest/tributary.c -ldl -lpthread
python3 test/chance.py build/r "${2:-1}" "${1:-200}"
one() { # one PROGRAM
  local p=build/r/${1%.*} want got k c=$cc
  [ "${1##*.}" = cpp ] && c=$cc++
  k=${p##*/p}
  $c -O$((k / 3 % 3)) -w -fopenmp "build/r/$1" -o "$p" -lm -latomic || {
    echo "WRONG $1 does not build"
    return
  }
  want=$($p) || {
    echo "WRONG $1 ends badly by itself"
    return
  }
  for k in 2 3 5; do
    got=$(timeout 60 env LD_PRELOAD="$PWD/build/tributary.so" LD_BIND_NOW=1 TRIBUTARY=$k TRIBUTARY_SERVICE=fork \
      TRIBUTARY_STATS=1 TRIBUTARY_ALWAYS=1 TRIBUTARY_LIMIT=20 "$p" 2>"$p.$k.err") \
      || got="$got (rc $?)"
    [ "$want" = "$got" ] || echo "WRONG $1, $k copies: want [$want] got [$got]"
  done
}
export -f one
printf '%s\n' build/r/*.c* | sed 's#.*/##' | xargs -P "$(nproc)" -I{} bash -c 'one {}' | tee build/r.out
echo "$([ -s build/r.out ] && echo FAIL || echo "ok  ") $(ls build/r/*.err | wc -l) runs of ${1:-200} programs, $(cat build/r/*.err | grep -c ': merged') loops merged, $(cat build/r/*.err | grep -c 'ran here') at home, $(wc -l <build/r.out) wrong"
[ ! -s build/r.out ]
