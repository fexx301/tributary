#!/bin/bash
# vx, jq, VIRTAX_API and VIRTAX_API_KEY
id() { jq -r .id; }
disk=$(vx disk from-image docker.io/library/busybox:1.37 --json | id); vx disk wait "$disk" >/dev/null
machine=$(vx machine create "$disk" --name original --memory 256M --wait --json -- sh -c 'mount -t tmpfs tmpfs /tmp; dd if=/dev/zero of=/tmp/x bs=1M count=64; sleep 1000000' | id)
write() { vx machine exec "$machine" --no-terminal -- sh -c 'dd if=/dev/zero of=/tmp/x bs=1M count=64 conv=notrunc 2>&1' | tail -1; }
sleep 3; write >/dev/null
echo "before a point:       $(write)"
for _ in 1 2 3 4 5; do
  point=$(vx machine capture "$machine" --json | id); vx point wait "$point" >/dev/null
  echo "right after a point:  $(write)"
  echo "and once more:        $(write)"
  vx point remove "$point" >/dev/null
done
vx machine stop "$machine" --force --wait >/dev/null; vx machine remove "$machine" --disks all >/dev/null
