#!/usr/bin/env bash
# Fetches G'MIC, the image processor behind plug-ins for GIMP and Krita, at fixed versions and builds it unchanged with Clang.
set -euo pipefail
cd "$(dirname "$0")/.."; mkdir -p build/gmic; cd build/gmic
fetch() { # fetch REPOSITORY COMMIT DIRECTORY
  [ -d "$3" ] || { git init -q "$3"; git -C "$3" fetch -q --depth 1 "https://github.com/$1" "$2" && git -C "$3" checkout -q FETCH_HEAD; }
}
fetch GreycLab/gmic 02656fd22228b249252d873184510f30a496d2b2 gmic & fetch GreycLab/CImg d2f3627a10e3b16aa461bf2dbafe3187b6ae133a cimg & wait
cd gmic/src; cp ../../cimg/CImg.h .
[ -s gmic_stdlib_community.h ] || curl -fsSL --retry 3 --connect-timeout 10 -m 60 https://gmic.eu/gmic_stdlib_community412.h -o gmic_stdlib_community.h
echo "95882b02e61396b0a9aae363bb11db201d20fe74833d5dc25f0a5804724f7fb6  gmic_stdlib_community.h" | sha256sum -c --quiet
flags="-std=c++11 -O2 -march=${MARCH:-native} -w -fopenmp -include cstdlib -include cstdio -Dcimg_use_openmp=1 -Dcimg_display=0 -Dcimg_use_png -Dcimg_use_zlib"
# shellcheck disable=SC2086
{ clang++ $flags -Dgmic_core -c gmic.cpp -o gmic.o & clang++ $flags -c gmic_cli.cpp -o cli.o; wait $!; clang++ -fopenmp gmic.o cli.o -o ../../../gmic.bin -lpng -lz -lpthread -lm; }
git diff --quiet -- gmic.cpp gmic.h gmic_cli.cpp && echo "G'MIC 4.1.2, unchanged, built with $(clang --version | head -1)"
