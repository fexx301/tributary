#!/usr/bin/env bash
# Earthrise, photographed by Bill Anders of Apollo 8 on 24 December 1968 (NASA, public domain), with noise added to it: build/earthrise.ppm.
# Needs djpeg and build/gmic.bin.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
curl -fsSL --retry 3 --connect-timeout 10 -m 60 \
  -A "earthrise.sh" https://upload.wikimedia.org/wikipedia/commons/a/a8/NASA-Apollo8-Dec24-Earthrise.jpg -o build/earth.jpg
echo "24fd2a4f833534ca6741ed96d03b028ac1d8fda2cd129ded4d208535f541d4da  build/earth.jpg" | sha256sum -c --quiet
djpeg -outfile build/earth.ppm build/earth.jpg
build/gmic.bin build/earth.ppm noise 30 cut 0,255 round o build/earthrise.ppm >/dev/null 2>&1
sha256sum build/earthrise.ppm
