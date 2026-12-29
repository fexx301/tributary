#!/usr/bin/env bash
# gcp.sh up|down|on NAME: WORKERS workers (2), of the type WORKER (n2-standard-8), and a control server in a Google Cloud network of their
# own, at the addresses
# mac/cluster.sh expects. The control server also holds the pool: on its boot disk, or on SSDS disks of its own if it has a
# type (CTL) that takes them. FROM is who may reach them by ssh, if not this address alone. Each server deletes itself after LIFE (4h),
# whatever happens to this script.
set -euo pipefail
project=${PROJECT:?} zone=${ZONE:-us-central1-a} region=${ZONE:-us-central1-a}
region=${region%-*} key=${KEY:?the private key to use}
g() { gcloud --project "$project" --quiet "$@" </dev/null; }
server() { # server NAME TYPE ADDRESS MORE...
  local name=$1 type=$2 address=$3
  shift 3
  g compute instances create "tributary-$name" --zone "$zone" --machine-type "$type" --image-family ubuntu-2604-lts-amd64 \
    --image-project ubuntu-os-cloud \
    --network-interface "subnet=tributary,private-network-ip=$address" --can-ip-forward --boot-disk-size 50GB --boot-disk-type pd-balanced \
    --no-service-account --no-scopes --metadata "enable-oslogin=FALSE,block-project-ssh-keys=TRUE,ssh-keys=ubuntu:$(cut -d' ' -f1-2 "$key.pub")" \
    --max-run-duration "${LIFE:-4h}" --instance-termination-action DELETE --labels tributary=test "$@" \
    --format 'value(name,status,scheduling.maxRunDuration.seconds)'
}
case $1 in
  up)
    g compute networks create tributary --subnet-mode custom --mtu 1500 >/dev/null # virtax's own wrapping needs 1500
    g compute networks subnets create tributary --network tributary --region "$region" --range 10.20.0.0/24 >/dev/null
    g compute firewall-rules create tributary-inside --network tributary --source-ranges 10.20.0.0/24 --allow all >/dev/null
    g compute firewall-rules create tributary-ssh --network tributary --source-ranges "${FROM:-$(curl -fsS https://checkip.amazonaws.com)/32}" \
      --allow tcp:22 >/dev/null
    own=()
    for ((i = 0; i < ${SSDS:-0}; i++)); do own+=(--local-ssd interface=NVME); done
    server ctl "${CTL:-e2-standard-2}" 10.20.0.201 ${own[@]+"${own[@]}"} &
    for i in $(seq 0 $((${WORKERS:-2} - 1))); do server "w$i" "${WORKER:-n2-standard-8}" "10.20.0.20$((i + 2))" --enable-nested-virtualization & done
    wait
    ;;
  down)
    # shellcheck disable=SC2046
    g compute instances delete $(g compute instances list --filter 'labels.tributary=test' --format 'value(name)') --zone "$zone" || true
    g compute firewall-rules delete tributary-inside tributary-ssh || true
    g compute networks subnets delete tributary --region "$region" || true
    g compute networks delete tributary || true
    echo "left with this label or name:"
    g compute instances list --filter 'labels.tributary=test' --format 'value(name)'
    g compute disks list --filter 'name~^tributary' --format 'value(name)'
    g compute networks list --filter 'name=tributary' --format 'value(name)'
    ;;
  on)
    at=$(g compute instances describe "tributary-$2" --zone "$zone" --format 'value(networkInterfaces[0].accessConfigs[0].natIP)')
    echo "$at"
    ;;
esac
