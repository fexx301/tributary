#!/usr/bin/env bash
# Programs that once got, or could have got, a wrong answer without a word. Each has to print what it prints without
# tributary.so, merged or run at home. Built and run as merge.sh does.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/h
cc=${CC:-clang}
here=$PWD
$cc -O2 -Wall -fPIC -shared -static-libgcc -o build/tributary.so guest/tributary.c -ldl -lpthread
$cc++ -O2 -w -fPIC -shared -o build/h/libdlib.so test/holes/14-lib.cpp
$cc -O2 -w -fPIC -shared -DLIB -o build/h/plug.so test/holes/15-dlopened-globals.c
$cc -O2 -w -fPIC -shared -DLIB -o build/h/libcount.so test/holes/61-thread-of-a-library.c -lpthread
for p in test/holes/*.c test/holes/*.cpp; do
  n=$(basename "${p%.*}")
  [ "$n" = 14-lib ] && continue
  c=$cc
  [ "${p##*.}" = cpp ] && c=$cc++
  $c -O2 -w -fopenmp "$p" -o "build/h/$n" -Lbuild/h $([[ $n = 14-* ]] \
    && echo -ldlib) $([[ $n = 61-* ]] \
      && echo -lcount) $([[ $n = 70-* ]] \
      && echo -latomic) -Wl,-rpath,"$here/build/h" -lm -ldl -lpthread
done
one() { # one PROGRAM COPIES
  local d want got rc=0 err=$here/build/h/$1.$2.err
  d=$(mktemp -d)
  cd "$d"
  cp "$here/build/h/plug.so" .
  want=$(timeout 40 "$here/build/h/$1" 2>/dev/null) || want="$want (rc $?)"
  got=$(timeout 40 env LD_PRELOAD="$here/build/tributary.so" LD_BIND_NOW=1 TRIBUTARY=$2 TRIBUTARY_SERVICE=fork \
    TRIBUTARY_STATS=1 TRIBUTARY_ALWAYS=1 TRIBUTARY_LIMIT=15 "$here/build/h/$1" 2>"$err") \
    || got="$got (rc $?)"
  local how
  how="$(grep -c ': merged' "$err" || true) merged, $(grep 'ran here' "$err" | sed 's/.*ran here: //; s/;.*//' | sort -u | paste -s -d, -)$(grep -o 'off: .*' "$err" | head -1)" \
    || true
  [[ $1 = 76-* && $how = 0* && $(uname -m) = x86_64 ]] && got="$got, but not merged"
  [ "$want" = "$got" ] && echo "ok   $1, $2 copies: [$got] $how" || echo "WRONG $1, $2 copies: want [$want] got [$got] $how"
}
export OMP_NUM_THREADS=4
for n in $(
  cd build/h
  ls | grep -E '^[0-9][0-9]-[^.]*$'
); do
  {
    export OMP_DYNAMIC=false
    [[ $n = 16-* ]] && export OMP_NUM_THREADS=8
    [[ $n = 22-* ]] && export OMP_DYNAMIC=true
    [[ $n = 27-* || $n = 30-* ]] && export OMP_NUM_THREADS=1
    (one "$n" 2)
    (one "$n" 3)
  } >"build/h/$n.out" 2>&1 &
  [ "$(jobs -r | wc -l)" -ge 6 ] && { wait -n || true; }
done
wait
cat build/h/*.out
! grep -q WRONG build/h/*.out
