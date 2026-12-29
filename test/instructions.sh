#!/usr/bin/env bash
# instructions.sh [FILES]: x86-64 only. The library puts a breakpoint on each atomic of a program (guest/atomics.h), so it has to know where each
# instruction begins: in the middle of one it would make another of it. Here it reads files that the system has, and objdump says where they begin.
set -euo pipefail
cd "$(dirname "$0")/.."
[ "$(uname -m)" = x86_64 ] || {
  echo "ok   nothing to do: on ARM each has four bytes"
  exit 0
}
mkdir -p build/i
rm -f build/i/*
${CC:-clang} -O2 -w -fopenmp -static-libgcc test/instructions.c -o build/instructions -ldl -lpthread
one() { # one FILE. A few differ by right: objdump reads data in between as code, and may be out of step after it
  local f=$1 k=build/i/${1//\//_}
  objdump -d -w "$f" | grep -E '^ +[0-9a-f]+:' >"$k.dump"
  sed -E 's/^ +([0-9a-f]+):.*/\1/' "$k.dump" | sort -u >"$k.theirs"
  build/instructions "$f" -a | sort -u >"$k.ours"
  build/instructions "$f" | sort -u >"$k.stops"
  grep -E ':.*\s(lock |mfence|pause)|\sxchg +.*[(:]' "$k.dump" | sed -E 's/^ +([0-9a-f]+):.*/\1/' | sort -u >"$k.atomics"
  comm -23 "$k.ours" "$k.theirs" >"$k.wrong"
  comm -23 "$k.stops" "$k.atomics" >"$k.besides"
  echo "$(wc -l <"$k.ours") $(wc -l <"$k.wrong") $(wc -l <"$k.stops") $(wc -l <"$k.besides") $f"
  rm "$k.dump" "$k.theirs" "$k.ours" "$k.atomics"
}
export -f one
[ $# -gt 0 ] \
  || set -- $(ls /lib/x86_64-linux-gnu/{libstdc++.so.6,libomp.so.5,libcrypto.so.3,libc.so.6,libm.so.6,libz.so.1} /usr/lib/llvm-*/bin/clang 2>/dev/null)
for f in "$@"; do readlink -f "$f"; done | sort -u | xargs -P "$(nproc)" -I{} bash -c 'one {}' | tee build/i.out | sort -rn
awk '
  {all += $1; wrong += $2; stops += $3; besides += $4}
  END {
    bad = wrong > all / 1e5
    printf "%s %d files: %d instructions, %d begin where objdump has none begin; %d stops, %d of them where it names no atomic\n", bad ? "FAIL" : "ok  ", NR, all, wrong, stops, besides
    exit bad
  }
' build/i.out
