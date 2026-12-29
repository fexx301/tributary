# shellcheck shell=sh
# How each of the twelve programs of docs/others.md is run, and what of its output counts. For test/others-check.sh, and for others-
# speed.sh, inside the machine.
what() { # what NAME: the arguments, its directory, and what of its output counts, as three lines
  case $1 in
    rsbench) echo "-t THREADS -m event -s small -l ${L:-1000000}|.|grep -i checksum said" ;;
    minibude) echo "--deck $O/minibude/data/${DECK:-bm1} -n ${L:-4096} -i 4|.|grep -aE '^ *- *-?[0-9]+\.[0-9]+ *$|valid|max_diff' said" ;;
    lavamd) echo "-cores THREADS -boxes1d ${L:-8}|.|sha256sum < result.txt" ;;
    srad) echo "${L:-60} 0.5 502 458 THREADS|a/b/c|sha256sum < image_out.pgm" ;;
    comd) echo "-x ${CELLS:-20} -y ${CELLS:-20} -z ${CELLS:-20} -N ${L:-20} -n 10|.|grep -E 'Initial energy|Final energy|eFinal|Final atom' said; awk '\$1 ~ /^[0-9]+\$/ && NF == 8 {print \$1, \$3, \$4, \$5, \$8}' said" ;;
    lulesh) echo "-s ${L:-$([ -n "${ALWAYS:-}" ] && echo 8 || echo 20)} -i $([ -n "${ALWAYS:-}" ] && echo 6 || echo 40)|.|grep -E 'Final Origin|Iteration count|Diff' said" ;;
    # its residual ends among the last digits of a double, where it differs from run to run: then it is solved, and else its first digits
    # count. How many rounds it does goes by the clock
    hpcg) echo "--nx=${L:-32} --rt=1|.|cat HPCG-Benchmark*.txt | grep -E 'Unpreconditioned CG|Preconditioned CG|Departure|::Number of (Equations|Nonzero)|HPCG result is VALID' | sed 's/with a GFLOP.*//; s/\\(SpMV\\|MG\\)=.*/\\1/'; awk -F= '/Scaled residual mean/ {if (\$2 + 0 > 0 && \$2 < 1e-19) print \"solved\"; else printf \"residual %.3g\\n\", \$2}' HPCG-Benchmark*.txt" ;;
    stream) echo "|.|grep Solution said" ;;
    # its sums are of doubles, in the order in which its threads end: the last digits differ from run to run
    ep) echo "|.|grep -E 'N=|No. Gaussian|^ *[0-9]+ +[0-9]+\.|Verification' said; awk '/Sums/ {printf \"Sums %.11e %.11e\\n\", \$3, \$4}' said" ;;
    fasttree) echo "-nt -quiet $O/fasttree/16S500/16S.${L:-1}.p|.|sha256sum < said" ;;
    tinyraytracer) echo "|.|sha256sum < out.ppm" ;;
    llama2c) echo "$O/llama2c/stories15M.bin -z $O/llama2c/tokenizer.bin -t 0 -s 1 -n ${L:-$([ -n "${ALWAYS:-}" ] && echo 5 || echo 120)}|.|cat said" ;;
  esac
}
