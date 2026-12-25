#!/usr/bin/env bash
# The twelve programs of docs/others.md with small problems: alone, and with processes for copies, 2 and 3. After test/others.sh.
# With ALWAYS=1 every loop is forced to be shared out, however short: slow, and the harder test. Each prints what it is compared by. A sum of floating-point numbers may come out as with as many threads as all copies have.
set -uo pipefail
cd "$(dirname "$0")/.."; T=$PWD O=$PWD/build/others threads=${THREADS:-3}; mkdir -p "$O/run"; rm -rf "$O"/run/*
what() { # what NAME: the arguments, its directory, and what of its output counts, as three lines
  case $1 in
    rsbench) echo "-t THREADS -m event -s small -l ${L:-1000000}|.|grep -i checksum said";;
    minibude) echo "--deck $O/minibude/data/bm1 -n ${L:-4096} -i 4|.|grep -aE '^ *- *-?[0-9]+\.[0-9]+ *$|valid|max_diff' said";;
    lavamd) echo "-cores THREADS -boxes1d ${L:-8}|.|sha256sum < result.txt";;
    srad) echo "${L:-60} 0.5 502 458 THREADS|a/b/c|sha256sum < image_out.pgm";;
    comd) echo "-x 20 -y 20 -z 20 -N ${L:-20} -n 10|.|grep -E 'Initial energy|Final energy|eFinal|Final atom' said; awk '\$1 ~ /^[0-9]+\$/ && NF == 8 {print \$1, \$3, \$4, \$5, \$8}' said";;
    lulesh) echo "-s ${L:-$([ -n "${ALWAYS:-}" ] && echo 8 || echo 20)} -i $([ -n "${ALWAYS:-}" ] && echo 6 || echo 40)|.|grep -E 'Final Origin|Iteration count|Diff' said";;
    hpcg) echo "--nx=${L:-32} --rt=1|.|cat HPCG-Benchmark*.txt | grep -E 'Unpreconditioned CG|Preconditioned CG|Departure|Scaled Residual|Number of (Equations|Nonzero)|HPCG result is VALID' | sed 's/with a GFLOP.*//; s/\(SpMV\|MG\)=.*/\1/'";;
    stream) echo "|.|grep Solution said";;
    ep) echo "|.|grep -E 'N=|No. Gaussian|Sums|^ *[0-9]+ +[0-9]+\.|Verification' said";;
    fasttree) echo "-nt -quiet $O/fasttree/16S500/16S.${L:-1}.p|.|sha256sum < said";;
    tinyraytracer) echo "|.|sha256sum < out.ppm";;
    llama2c) echo "$O/llama2c/stories15M.bin -z $O/llama2c/tokenizer.bin -t 0 -s 1 -n ${L:-$([ -n "${ALWAYS:-}" ] && echo 5 || echo 120)}|.|cat said";;
  esac
}
run() { # run NAME DIRECTORY THREADS ENVIRONMENT...
  local n=$1 d=$O/run/$1.$2 t=$3 a dir; shift 3; IFS='|' read -r a dir _ < <(what "$n"); a=${a//THREADS/$t}; mkdir -p "$d/$dir" "$d/data/srad"; cp "$O/picture.pgm" "$d/data/srad/image.pgm"
  # shellcheck disable=SC2086
  (cd "$d/$dir" && s=$(date +%s%N); timeout "${LIMIT:-60}" env OMP_NUM_THREADS="$t" "$@" "$O/bin/$n" $a > said 2> err; echo $? > rc; echo $((($(date +%s%N) - s) / 1000000)) > ms)
}
result() { local d=$O/run/$1.$2 dir f; IFS='|' read -r _ dir f < <(what "$1"); (cd "$d/$dir" && echo "rc $(cat rc)"; eval "$f") 2>&1; }
at() { cat "$O/run/$1.$2/$(what "$1" | cut -d'|' -f2)/$3"; }
# srad wants a picture that is not in the repository: 502 by 458, the same each time
[ -f "$O/picture.pgm" ] || awk 'BEGIN {print "P2\n458 502\n255"; for (i = 0; i < 502; i++) for (j = 0; j < 458; j++) print int(127 + 60 * sin(i / 19) * cos(j / 23) + (i * 7919 + j * 104729) % 61)}' > "$O/picture.pgm"
one() { # one NAME
  local n=$1 c got want how verdict; run "$n" home "$threads" A=1; want=$(result "$n" home)
  for c in 2 3; do
    run "$n" "$c" "$threads" LD_PRELOAD="$T/build/tributary.so" LD_BIND_NOW=1 TRIBUTARY=$c TRIBUTARY_SERVICE=fork TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=40 ${ALWAYS:+TRIBUTARY_ALWAYS=1}; got=$(result "$n" "$c")
    verdict="WRONG $n, $c copies"
    if [ "$got" = "$want" ]; then verdict="ok   $n, $c copies: the same"; else
      # Some do not give the same twice: they add up in the order in which their threads end, or go on for as long as a clock says
      for k in 1 2 3 4 5 6 7 8; do for t in $((threads * c)) "$threads"; do run "$n" "home$c" "$t" A=1
        [ "$got" = "$(result "$n" "home$c")" ] && { verdict="ok   $n, $c copies: as alone with $t threads"; [ "$k" = 1 ] || verdict="$verdict, in one run of $k"; break 2; }; done; done; fi
    how=$(at "$n" "$c" err | grep -oE '(: merged|ran here: [^;0-9]*|off: .*|cannot be shared out|it stays here|from now on it runs here)' | sort | uniq -c | sort -rn | tr -s ' \n' ' ' | cut -c1-170)
    echo "$verdict; $(wc -l <<<"$want") lines; $(at "$n" home ms) ms alone, $(at "$n" "$c" ms) with it;$how"
  done; }
for n in ${ONLY:-rsbench minibude lavamd srad comd lulesh hpcg stream ep fasttree tinyraytracer llama2c}; do one "$n" > "$O/run/$n.out" 2>&1 & [ "$(jobs -r | wc -l)" -ge "${ATONCE:-2}" ] && { wait -n || true; }; done; wait
cat "$O"/run/*.out; ! grep -qE "^WRONG|rc [1-9]" "$O"/run/*.out
