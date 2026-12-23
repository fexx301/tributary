#!/usr/bin/env bash
# Fetches XSBench, a neutron transport benchmark of Argonne's, at a fixed commit and builds it unchanged with Clang.
set -euo pipefail
cd "$(dirname "$0")/.."; mkdir -p build; commit=ba08e52
[ -d build/xsbench ] || git clone -q https://github.com/ANL-CESAR/XSBench build/xsbench
git -C build/xsbench checkout -q $commit; cd build/xsbench/openmp-threading
clang -std=gnu99 -O3 -march="${MARCH:-native}" -w -fopenmp -DOPENMP Main.c io.c Simulation.c GridInit.c XSutils.c Materials.c -lm -o ../../XSBench
git diff --quiet && echo "XSBench $commit, unchanged, built with $(clang --version | head -1)"
