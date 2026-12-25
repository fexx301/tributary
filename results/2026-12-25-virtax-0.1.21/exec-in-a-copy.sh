#!/bin/bash
# vx, jq, VIRTAX_API and VIRTAX_API_KEY
id() { jq -r .id; }
disk=$(vx disk from-image docker.io/library/busybox:1.37 --json | id); vx disk wait "$disk"
machine=$(vx machine create "$disk" --name original --wait --json -- sleep 1000000 | id)
vx machine exec "$machine" --no-terminal -- sleep 7777 &   # whoever asked for it stays there all the while
sleep 4
point=$(vx machine capture "$machine" --json | id); vx point wait "$point"
disk=$(vx disk copy "$(vx point get "$point" --json | jq -r '.disks[0].disk')" --json | id); vx disk wait "$disk"
copy=$(vx machine create "$disk" --point "$point" --name copy --wait --json | id)
runs() { vx machine exec "$1" --no-terminal -- sh -c 'ps | grep "[s]leep 7777" > /dev/null && echo runs || echo gone'; }
for _ in 1 2 3 4 5; do echo "original: $(runs "$machine"), copy: $(runs "$copy")"; sleep 10; done
vx machine exec "$copy" --no-terminal -- dmesg | grep caller
