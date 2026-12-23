#!/usr/bin/env bash
# The same calls on the two workers that mac/cluster.sh sets up, run on ctl: half the copies wake on the other server.
set -euo pipefail
cd "$(dirname "$0")"
version=${VIRTAX_VERSION:-0.1.19} registry=10.20.0.201:5000 first=10.20.0.202
. ./lib.sh
. ~/v/env
echo "== images"; images "$registry"
echo "== the host service"
grep -q host_services ~/v/cluster.toml || service_toml "$registry" "$VIRTAX_API" >> ~/v/cluster.toml
(cd ~/v && ./virtax-install up cluster.toml > install-2.log 2>&1) || { tail -30 ~/v/install-2.log; exit 1; }
vx node list
mkdir -p work && cd work
for at in $first 10.20.0.203; do
  up=; for _ in $(seq 60); do ssh -n "ubuntu@$at" "curl -s -m 2 -o /dev/null http://$service/" && { up=1; break; }; sleep 1; done
  [ -n "$up" ] || { echo "the host service does not answer on $at"; ssh -n "ubuntu@$at" "sudo tail -5 /var/lib/virtax/services/host/tributary/log; sudo journalctl -u virtax-worker -n 15 --no-pager -o cat"; exit 1; }
done
ORIGINAL_ON=worker-0 run "$registry" arm64 $((copies / 2)) ssh -n "ubuntu@$first"
