#!/usr/bin/env bash
# The same calls on the two workers that mac/cluster.sh sets up, run on ctl: half the copies wake on the other server.
set -euo pipefail
cd "$(dirname "$0")"
version=${VIRTAX_VERSION:-0.1.28} registry=10.20.0.201:5000 first=10.20.0.202
. ./lib.sh
. ~/v/env
echo "== images"
images "$registry"
echo "== the host service"
serve "$registry" "$VIRTAX_API" ~/v
vx node list
mkdir -p work && cd work
for at in $first 10.20.0.203; do
  up=
  for _ in $(seq 60); do
    ssh -n "ubuntu@$at" "curl -s -m 2 -o /dev/null http://$service/" && {
      up=1
      break
    }
    sleep 1
  done
  [ -n "$up" ] || {
    echo "the host service does not answer on $at"
    ssh -n "ubuntu@$at" "sudo tail -5 /var/lib/virtax/services/host/tributary/log; sudo journalctl -u virtax-worker -n 15 --no-pager -o cat"
    exit 1
  }
done
ORIGINAL_ON=worker-0 run "$registry" "${ARCHITECTURE:-arm64}" $((copies / 2)) ssh -n "ubuntu@$first"
