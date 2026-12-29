#!/usr/bin/env bash
# Fetches smallpt, Kevin Beason's path tracer in 99 lines, and builds it unchanged with Clang. It writes its picture to image.ppm.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/smallpt
page=${SMALLPT_PAGE:-https://www.kevinbeason.com/smallpt/smallpt.txt} sum=43fcaca577824073f2ab384c0aa0fda5acdd57b6dee5041bdaa1d99a37f69fa1
right() { echo "$sum  build/smallpt/smallpt.cpp" | sha256sum -c --status 2>/dev/null; }
# its page is not always there; the Internet Archive has the same file
for from in "$page" "https://web.archive.org/web/2024id_/https://www.kevinbeason.com/smallpt/smallpt.txt"; do
  right || curl -fsSL --retry 3 --connect-timeout 10 -m 60 "$from" -o build/smallpt/smallpt.cpp || true
done
right || {
  echo "smallpt could not be fetched as it was"
  exit 1
}
clang++ -std=c++98 -O3 -march="${MARCH:-native}" -w -fopenmp -include stdio.h build/smallpt/smallpt.cpp -o build/smallpt.bin
