#!/usr/bin/env bash
# Installs a one-server virtax here, with Tributary's host service. Source it from the repository's root.
# Use a server you can wipe: virtax has no uninstall. Needs KVM, a kernel of 6.17 or later, docker, node 22, jq, gcc.
set -euo pipefail
version=${VIRTAX_VERSION:-0.1.28}
. ./lib.sh
pool=${POOL_GIB:-16}
base=https://storage.googleapis.com/virtax-releases out=$PWD/work
mkdir -p "$out"
read -r card addr < <(ip -j route get 1.1.1.1 | jq -r '.[0] | "\(.dev) \(.prefsrc)"')
echo "== $(uname -r), $(nproc) processors, $(lscpu | sed -n 's/^Model name: *//p')"

echo "== images"
docker run -d -p 5000:5000 --name tributary-registry registry:2 >/dev/null
images localhost:5000

echo "== virtax $version"
# a worker that has less than 20 GiB free holds its machines' writes back, and a machine then never finishes booting
free=$(df -BG --output=avail /var/lib | tail -1 | tr -dc 0-9)
[ $((free - pool)) -ge 21 ] || {
  echo "$free GiB free here: a worker keeps 20, and the pool may take $pool"
  exit 1
}
install -d -m 700 ~/.ssh
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub >>~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
chmod go-w ~
sudo systemctl start ssh
ssh-keyscan -H "$addr" >>~/.ssh/known_hosts 2>/dev/null
sudo sysctl -qw net.ipv4.conf.all.rp_filter=2
sudo iptables -I FORWARD -s 10.64.0.0/10 -j ACCEPT
sudo iptables -I FORWARD -d 10.64.0.0/10 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
cd "$out"
curl -fsSLO "$base/releases/$version/virtax-install-linux-x86_64"
curl -fsSLO "$base/releases/$version/SHA256SUMS"
grep ' virtax-install-linux-x86_64$' SHA256SUMS | sha256sum -c --quiet
install -m 755 virtax-install-linux-x86_64 virtax-install
./virtax-install init --example single-node >/dev/null
sed -i "s/^version = \"latest\"/version = \"$version\"/; s/ubuntu@192\.0\.2\.10/$USER@$addr/; s/192\.0\.2\.10/$addr/g; s/^outside = .*/outside = \"$card\"/; s/^size = \"64GiB\"/size = \"${pool}GiB\"/" cluster.toml
sed -i "s/^\[\[worker\]\]/[[worker]]\nlongest = ${LONGEST:-32}/" \
  cluster.toml # layers of memory before the worker merges them, 8 unless given: after a merge the next point saves all of it again
./virtax-install up cluster.toml >install.log 2>&1 || {
  tail -30 install.log
  exit 1
}
curl -fsSL "$base/install-vx.sh" | VIRTAX_VERSION=$version sh >/dev/null
export PATH="$HOME/.local/bin:$PATH" VIRTAX_API=$addr
VIRTAX_API_KEY=$(cat .virtax-state/api-key)
export VIRTAX_API_KEY
[ -z "${GITHUB_ACTIONS:-}" ] || echo "::add-mask::$VIRTAX_API_KEY"

echo "== the host service"
service_toml "$addr:5000" "$addr" >>cluster.toml
./virtax-install up cluster.toml >install-2.log 2>&1 || {
  tail -30 install-2.log
  exit 1
}
log=/var/lib/virtax/services/host/tributary/log
trap 'code=$?; [ $code = 0 ] || { echo "== the host service said"; sudo tail -n 20 $log || true; }' EXIT
up=
for _ in $(seq 60); do
  curl -s -m 2 -o /dev/null "http://$service/" && {
    up=1
    break
  }
  sleep 1
done
[ -n "$up" ] || {
  echo "the host service does not answer"
  exit 1
}
