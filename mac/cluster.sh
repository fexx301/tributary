#!/usr/bin/env bash
# Runs on ctl: a shared pool over NVMe/TCP, a registry, and virtax on two workers. Then ~/v/env has the way in.
set -euo pipefail
version=${VIRTAX_VERSION:-0.1.19}; base=https://storage.googleapis.com/virtax-releases; me=10.20.0.201
nqn=nqn.2026-12.tributary:pool nguid=5f0c1c9e8a7b4c1d9e2f3a4b5c6d7e8f service=10.64.255.200
mkdir -p ~/v && cd ~/v
echo "== tools"
sudo apt-get update -qq; sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io jq gcc libc6-dev >/dev/null
node=$(curl -fsSL https://nodejs.org/dist/latest-v24.x/SHASUMS256.txt | awk '/linux-arm64.tar.gz$/{print}'); file=${node##* }
[ -f "$file" ] || curl -fsSLO "https://nodejs.org/dist/latest-v24.x/$file"; echo "$node" | sha256sum -c --quiet
sudo tar -xzf "$file" -C /usr/local --strip-components=1
sudo docker run -d --restart always -p $me:5000:5000 --name registry registry:2 >/dev/null 2>&1 || true
echo '{"insecure-registries":["10.20.0.201:5000"]}' | sudo tee /etc/docker/daemon.json >/dev/null; sudo systemctl restart docker
echo "== pool"
c=/sys/kernel/config/nvmet; truncate -s 300G pool.img; sudo modprobe nvmet-tcp
[ -d $c/subsystems/$nqn ] || sudo bash -ec "mkdir -p $c/subsystems/$nqn/namespaces/1 $c/ports/1; echo 1 > $c/subsystems/$nqn/attr_allow_any_host
cd $c/subsystems/$nqn/namespaces/1; echo -n $PWD/pool.img > device_path; echo $nguid > device_nguid; echo 1 > enable
cd $c/ports/1; echo tcp > addr_trtype; echo ipv4 > addr_adrfam; echo $me > addr_traddr; echo 4420 > addr_trsvcid; ln -s $c/subsystems/$nqn $c/ports/1/subsystems/$nqn"
echo "== virtax $version"
grep -qF "$(cut -d' ' -f2 ~/.ssh/id_ed25519.pub)" ~/.ssh/authorized_keys || cat ~/.ssh/id_ed25519.pub >> ~/.ssh/authorized_keys
ssh-keyscan $me 10.20.0.202 10.20.0.203 > ~/.ssh/known_hosts 2>/dev/null
for f in virtax-install-linux-aarch64 vx-linux-aarch64.tar.gz SHA256SUMS; do curl -fsSLO "$base/releases/$version/$f"; done
grep -E ' (virtax-install-linux-aarch64|vx-linux-aarch64.tar.gz)$' SHA256SUMS | sha256sum -c --quiet
install -m 755 virtax-install-linux-aarch64 virtax-install; tar -xzf vx-linux-aarch64.tar.gz; sudo install -m 755 "$(find . -name vx -type f | head -1)" /usr/local/bin/vx
cat > cluster.toml <<TOML
[release]
url = "$base"
version = "$version"
[cluster]
name_servers = ["1.1.1.1", "8.8.8.8"]
[cluster.worker]
outside = "enp0s1"
[cluster.worker.storage.target]
paths = ["$me:4420"]
subsystem = "$nqn"
[cluster.worker.storage.pools.data]
nguid = "$nguid"
[[control]]
name = "ctl-0"
ssh = "ubuntu@$me"
at = "$me"
TOML
for i in 0 1; do cat >> cluster.toml <<TOML
[[worker]]
name = "worker-$i"
ssh = "ubuntu@10.20.0.20$((i + 2))"
at = "10.20.0.20$((i + 2))"
[worker.storage.target]
host_nqn = "nqn.2014-08.tributary:worker-$i"
host_id = "$(cat /proc/sys/kernel/random/uuid)"
TOML
done
./virtax-install up cluster.toml > install.log 2>&1 || { tail -40 install.log; exit 1; }
echo "export VIRTAX_API=$me VIRTAX_API_KEY=$(cat .virtax-state/api-key)" > env; . ./env
vx node list
