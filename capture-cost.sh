#!/usr/bin/env bash
# What a point costs the machine it is taken of, and a copy made from it: test/after-capture.c before and after, and in a copy.
cd "$(dirname "$0")" && . ./one-server.sh
gcc -O2 -static -o ac ../test/after-capture.c
printf 'FROM scratch\nCOPY ac /ac\n' > ac.docker; mkdir -p acd && cp ac acd/
docker build -q -t localhost:5000/ac:1 -f ac.docker acd >/dev/null; docker push -q localhost:5000/ac:1
credential=$(printf none | vx registry-credential create "$addr:5000" --username none --password-stdin --json | jq -r .id)
boot=$(vx disk from-image "$addr:5000/ac:1" --credentials "$credential" --json | jq -r .id); vx disk wait "$boot"
machine=$(timeout 60 vx machine create "$boot" --name ac --memory 1G --wait --json -- /ac | jq -r .id)
lines() { vx machine logs "$1" 2>/dev/null | grep -c arithmetic || true; }
upto() { for _ in $(seq 90); do [ "$(lines "$1")" -ge "$2" ] && return; sleep 1; done; echo "too slow: $(lines "$1") lines"; }
grep AnonHuge /proc/meminfo; cat /sys/kernel/mm/transparent_hugepage/enabled
upto "$machine" 4; echo "RESULT before a point"; vx machine logs "$machine" | grep arithmetic | tail -3 | sed 's/^/RESULT /'
n=$(lines "$machine"); point=$(vx machine capture "$machine" --json | jq -r .id); vx point wait "$point"
upto "$machine" $((n + 6)); echo "RESULT after it (line $n on)"; vx machine logs "$machine" | grep arithmetic | tail -n +$((n + 1)) | head -6 | sed 's/^/RESULT /'
disk=$(vx disk copy "$(vx point get "$point" --json | jq -r '.disks[] | select(.name == "boot") | .disk')" --json | jq -r .id); vx disk wait "$disk"
copy=$(vx machine create "$disk" --point "$point" --name copy --wait --json | jq -r .id)
upto "$copy" 5; echo "RESULT in a copy, beside the original"; vx machine logs "$copy" | grep arithmetic | head -6 | sed 's/^/RESULT /'
