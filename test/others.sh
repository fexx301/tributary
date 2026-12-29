#!/usr/bin/env bash
# Fetches the twelve programs of docs/others.md at fixed versions, and builds them with Clang without a change to their sources, into
# build/others/bin.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/others/bin build/others/log
cd build/others
O=$PWD
march=${MARCH:-native}
fetch() { # fetch REPOSITORY COMMIT DIRECTORY
  [ -d "$3" ] || {
    git init -q "$3"
    for _ in 1 2 3; do
      git -C "$3" fetch -q --depth 1 "https://github.com/$1" "$2" && break
      sleep 3
    done
    git -C "$3" checkout -q FETCH_HEAD
  }
}
fetch ANL-CESAR/RSBench 34b644787ea9af4fb188e1253da72e09bbed9989 rsbench &
fetch UoB-HPC/miniBUDE 2b23c27e80792f48fdf12a3ed232620160979e4c minibude &
fetch yuhc/gpu-rodinia 9c10d3ea16ddba2ba057cc3951a9efc4c2cc18a4 rodinia &
fetch ECP-copa/CoMD 3d48396b77ca8caa3124bc2391f9139c3ffb556c comd &
fetch LLNL/LULESH 3e01c40b3281aadb7f996525cdd4a3354f6d3801 lulesh &
fetch HPCG-benchmark/hpcg 114602d458d1034faa52b71e4c15aba9b3a17698 hpcg &
fetch jeffhammond/STREAM 6703f7504a38a8da96b353cadafa64d3c2d7a2d3 stream &
fetch GMAP/NPB-CPP 5bc1e2c4aca09f4ebae370b80f8f335a76e162ef npb &
fetch morgannprice/fasttree b6fda79241c7f87198da80e70d3e63de9fc8f9f7 fasttree &
fetch ssloy/tinyraytracer ce6b7852b7de11d485c017e16a9b990b94a66322 tinyraytracer &
fetch karpathy/llama2.c 350e04fe35433e6d2941dce5a1f53308f87058eb llama2c &
wait
# -w and the two after it: some are of a time when C let one call what was not declared
c="clang -O2 -march=$march -fopenmp -w -Wno-error=implicit-function-declaration -Wno-error=implicit-int" cc="clang++ -O2 -march=$march -fopenmp -w"
b() {
  local n=$1 d=$2
  shift 2
  (cd "$d" && "$@" -o "$O/bin/$n" -lm) >"log/$n" 2>&1 && echo "built $n" || {
    echo "NOT BUILT $n: $(grep -m1 -i error "log/$n" | cut -c1-160)"
    touch log/failed
  }
}
rm -f log/failed
clang -O2 -fPIC -shared -o bin/clock.so ../../test/clock.c
# what their own build systems would write into a header or say on the command line
v='"-"'
for k in VARIANT HOSTNAME KERNEL_NAME KERNEL_RELEASE PROCESSOR COMPILER COMPILER_VERSION CFLAGS LDFLAGS; do
  echo "#define CoMD_$k $v"
done >comd/src-openmp/CoMD_info.h
mkdir -p minibude/gen
printf '#pragma once\n#include <string>\n#include <utility>\n#include <vector>\nstatic const std::vector<std::pair<std::string, std::string>> COMPILE_COMMANDS{};\n#define CMAKE_CXX_COMPILER "clang++"\n' >minibude/gen/meta_build.h
printf '#pragma once\n#define MINIBUDE_VERSION "-"\n#define GIT_HEAD_SHA1 "-"\n#define GIT_IS_DIRTY "0"\n#define GIT_COMMIT_DATE_ISO8601 "-"\n#define GIT_COMMIT_SUBJECT "-"\n' >minibude/gen/meta_vcs.h
(cd npb/NPB-OMP/sys && clang++ -w -O1 -fopenmp setparams.cpp -o setparams && cd ../EP && for class in ${NPB_CLASS:-W}; do
  ../sys/setparams ep "$class" >/dev/null
done)
# the smallest model that llama2.c names in its README
model="cd590644d963867a2b6e5a1107f51fad663c41d79c149fbecbbb1f95fa81f49a  llama2c/stories15M.bin"
sha256sum -c --status <<<"$model" 2>/dev/null \
  || curl -fsSL --retry 3 -o llama2c/stories15M.bin https://huggingface.co/karpathy/tinyllamas/resolve/main/stories15M.bin
sha256sum -c --status <<<"$model" || {
  echo "NOT FETCHED: llama2.c's model"
  touch log/failed
}
[ -d fasttree/16S500 ] || tar -xzf fasttree/16S_500.tar.gz -C fasttree
# shellcheck disable=SC2086
{
  b rsbench rsbench/openmp-threading sh -c "$c *.c \"\$@\"" - &
  b minibude minibude $cc -std=c++17 -DOMP -DUSE_PPWI=16 -Igen -Isrc -Isrc/omp src/main.cpp &
  b lavamd rodinia/openmp/lavaMD sh -c "$c -DOUTPUT main.c kernel/kernel_cpu.c util/*/*.c \"\$@\"" - &
  b srad rodinia/openmp/srad/srad_v1 $c main.c &
  b comd comd/src-openmp sh -c "$c -std=c99 -D_GNU_SOURCE -DDOUBLE *.c \"\$@\"" - &
  b lulesh lulesh sh -c "$cc -DUSE_MPI=0 *.cc \"\$@\"" - &
  b hpcg hpcg sh -c "$cc -DHPCG_NO_MPI -Isrc src/*.cpp testing/*.cpp \"\$@\" || $cc -DHPCG_NO_MPI -Isrc src/*.cpp \"\$@\"" - &
  b stream stream $c "-DSTREAM_ARRAY_SIZE=${STREAM_SIZE:-20000000}" -DNTIMES=20 -mcmodel=${CMODEL:-small} stream.c &
  b ep npb/NPB-OMP/EP $cc -I../common ep.cpp ../common/c_print_results.cpp ../common/c_randdp.cpp ../common/c_timers.cpp ../common/wtime.cpp &
  b fasttree fasttree $c -DOPENMP -O3 FastTree.c &
  b tinyraytracer tinyraytracer $cc -std=c++20 tinyraytracer.cpp &
  b llama2c llama2c clang -Ofast -march=$march -fopenmp -w run.c &
  wait
}
[ ! -f log/failed ]
