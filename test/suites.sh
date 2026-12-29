#!/usr/bin/env bash
# suites.sh [PART OF]: programs that others wrote to test an OpenMP: those of LLVM, whose OpenMP this library stands before, and of the OpenMP
# Validation and Verification suite. Each runs alone and then on 2 and on 3 copies of its process, with every loop forced. It has to end as it does
# alone, and to say the same if it always says the same alone. "suites.sh 1 4" takes the first quarter of them. Needs git, clang, libomp-
# dev, libatomic
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/s/bin
cc=${CC:-clang}
$cc -O2 -Wall -fPIC -shared -static-libgcc -o build/tributary.so guest/tributary.c -ldl -lpthread
export cc SO=$PWD/build/tributary.so OMP_NUM_THREADS=4
cd build/s
[ -d llvm ] || {
  git clone -q --depth 1 --branch llvmorg-21.1.8 --filter=blob:none --sparse https://github.com/llvm/llvm-project llvm 2>/dev/null
  git -C llvm sparse-checkout set openmp/runtime/test
}
[ -d vv ] || {
  git init -q vv
  git -C vv fetch -q --depth 1 https://github.com/OpenMP-Validation-and-Verification/OpenMP_VV b56395caed85f48a03f12e92a422a1c9ac865eb8
  git -C vv checkout -q FETCH_HEAD
}
# Left out are redetect.c, which forks with a line still in its buffer, so that it comes out twice, while the library has it out before; and
# teams-distr-on-host.c, where two threads print parts of a line at once
one() { # one FILE
  local f=$1 n c=$cc k r merged B=$PWD/bin
  n=$(echo "$f" | tr '/ ' '__')
  [ "${f##*.}" = cpp ] && c=$cc++
  timeout 60 "$c" -O1 -w -fopenmp -I"$(dirname "$f")" -Illvm/openmp/runtime/test -Illvm/openmp/runtime/test/ompt \
    -Ivv/ompvv "$f" -o "bin/$n" -lm -lpthread -latomic >"bin/$n.cc" 2>&1 \
    || {
      echo "none $n"
      return
    } # for a device, say, or of a newer OpenMP
  run() {
    local rc _
    for _ in 1 2 3 4 5 6; do # libomp's own: two of these programs end so now and then, alone too, one of them one time in five
      rc=0
      (cd "$(mktemp -d)" && timeout -k 2 "$1" env "${@:3}" "$B/$n" >"$B/$n.$2.out" 2>"$B/$n.$2.err") 2>/dev/null || rc=$?
      grep -q 'Assertion failure at kmp_tasking.cpp(4134)' "$B/$n.$2.err" || break
    done
    {
      sort "$B/$n.$2.out"
      printf '\nends with %s\n' $rc
    } >"$B/$n.$2"
  } # which of two threads says something first is chance
  run 15 a A=1
  run 15 b A=1
  [ "$(tail -c4 "bin/$n.a")" = 124 ] && {
    echo "none $n"
    return
  }
  for k in 2 3; do
    run 40 $k LD_PRELOAD="$SO" LD_BIND_NOW=1 TRIBUTARY=$k TRIBUTARY_SERVICE=fork TRIBUTARY_STATS=1 TRIBUTARY_ALWAYS=1 TRIBUTARY_LIMIT=12
    # some have 10,000 loops of a microsecond: not forced, they stay at home
    [ "$(tail -c4 "bin/$n.$k")" = 124 ] \
      && run 40 $k LD_PRELOAD="$SO" LD_BIND_NOW=1 TRIBUTARY=$k TRIBUTARY_SERVICE=fork TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=12
    merged=$(grep -c 'tributary:.*: merged' "bin/$n.$k.err" || true)
    r=ok
    for _ in {1..40}; do # does it always say the same, and end so?
      if cmp -s "bin/$n.a" "bin/$n.b"; then
        cmp -s "bin/$n.a" "bin/$n.$k" && r=ok && break
      else
        grep -qx "$(tail -1 "bin/$n.$k")" "bin/$n.a" "bin/$n.b" && r=ok && break
      fi
      r=DIFFERS
      run 15 b A=1
    done
    echo "$r $merged $n, $k copies: $(tail -1 "bin/$n.$k"), alone: $(tail -1 "bin/$n.a")"
  done
}
export -f one
find llvm/openmp/runtime/test vv/tests -name '*.c' -o -name '*.cpp' | grep -vE 'affinity/redetect.c|teams/teams-distr-on-host.c' | sort \
  | awk -v k="${1:-1}" -v n="${2:-1}" 'NR % n == k % n' \
  | xargs -P "$(nproc)" -I{} bash -c 'one {}' >out."${1:-1}"
grep DIFFERS out."${1:-1}" || true
awk '
  /^none/ {none++; next}
  {runs++; merged += $2; if (!($3 in seen)) programs++; seen[$3]; if ($2) with[$3]; if ($1 != "ok") bad++}
  END {
    for (p in with) w++
    printf "%d runs of %d programs, %d of them with loops merged, %d loops; %d differ; %d do not build here or take too long alone\n", runs, programs, w, merged, bad, none
  }
' out."${1:-1}"
