#!/bin/sh
# Runs on ctl, after each start of it: serves pool.img to the workers over NVMe/TCP. virtax wants 64 GiB for each worker.
set -e
mkdir -p ~/v; cd ~/v; truncate -s 300G pool.img; sudo modprobe nvmet-tcp 2>/dev/null || { sudo apt-get update -qq; sudo apt-get install -y -qq "linux-modules-extra-$(uname -r)" >/dev/null; sudo modprobe nvmet-tcp; }
pool=$HOME/v/pool.img; ssds=$(ls /dev/disk/by-id/google-local-nvme-ssd-* 2>/dev/null | grep -v part || true)
if [ -n "$ssds" ]; then [ -e /dev/md0 ] || sudo mdadm --create /dev/md0 --run --force --level 0 --raid-devices "$(echo "$ssds" | wc -l)" $ssds; pool=/dev/md0; fi # the server's own disks, if it has some
n=nqn.2026-12.tributary:pool; c=/sys/kernel/config/nvmet; [ -d $c/subsystems/$n ] && exit 0
sudo sh -ec "mkdir -p $c/subsystems/$n/namespaces/1 $c/ports/1; echo 1 > $c/subsystems/$n/attr_allow_any_host
cd $c/subsystems/$n/namespaces/1; echo -n $pool > device_path; echo 5f0c1c9e8a7b4c1d9e2f3a4b5c6d7e8f > device_nguid; echo 1 > enable
cd $c/ports/1; echo tcp > addr_trtype; echo ipv4 > addr_adrfam; echo 10.20.0.201 > addr_traddr; echo 4420 > addr_trsvcid; ln -s $c/subsystems/$n $c/ports/1/subsystems/$n"
