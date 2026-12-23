#!/usr/bin/env bash
# Fetches smallpt, Kevin Beason's path tracer in 99 lines, and builds it unchanged with Clang. It writes its picture to image.ppm.
set -euo pipefail
cd "$(dirname "$0")/.."; mkdir -p build/smallpt; sum=${SMALLPT_SUM:-}
[ -s build/smallpt/smallpt.cpp ] || curl -fsSL https://www.kevinbeason.com/smallpt/smallpt.txt -o build/smallpt/smallpt.cpp
sha256sum build/smallpt/smallpt.cpp
clang++ -std=c++98 -O3 -march="${MARCH:-native}" -w -fopenmp -include stdio.h build/smallpt/smallpt.cpp -o build/smallpt.bin
