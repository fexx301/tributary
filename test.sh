#!/usr/bin/env bash
# Installs a one-server virtax here, with Tributary's host service, and has a machine fork itself ROUNDS times.
# Use a server you can wipe: virtax has no uninstall. Needs KVM, a kernel of 6.17 or later, docker, node 22, jq, gcc.
set -euo pipefail
cd "$(dirname "$0")"
version=${VIRTAX_VERSION:-0.1.19} rounds=${ROUNDS:-20} copies=${COPIES:-4} limit_ms=${LIMIT_MS:-2000}
pool=${POOL_GIB:-16}
base=https://storage.googleapis.com/virtax-releases service=10.64.255.200 out=$PWD/work
mkdir -p "$out"
read -r card addr < <(ip -j route get 1.1.1.1 | jq -r '.[0] | "\(.dev) \(.prefsrc)"')
echo "== $(uname -r), $(nproc) processors, $(lscpu | sed -n 's/^Model name: *//p')"

echo "== images"
npm ci --silent && npm test --silent
mkdir -p build && cp -r host/service.mjs node_modules build/ # whole: the SDK reads its .proto files as it runs
gcc -O2 -static -Wall -o build/fork guest/fork.c
cp "$(command -v node)" build/node
docker run -d -p 5000:5000 --name tributary-registry registry:2 >/dev/null
printf 'FROM scratch\nCOPY node service.mjs /\nCOPY node_modules /node_modules\nENTRYPOINT ["/node"]\n' | docker build -q -t "localhost:5000/service:1" -f - build >/dev/null
printf 'FROM busybox:1.37\nCOPY fork /bin/fork\n' | docker build -q -t "localhost:5000/guest:1" -f - build >/dev/null
docker push -q localhost:5000/service:1; docker push -q localhost:5000/guest:1

echo "== virtax $version"
# a worker that has less than 20 GiB free holds its machines' writes back, and a machine then never finishes booting
free=$(df -BG --output=avail /var/lib | tail -1 | tr -dc 0-9)
[ $((free - pool)) -ge 21 ] || { echo "$free GiB free here: a worker keeps 20, and the pool may take $pool"; exit 1; }
install -d -m 700 ~/.ssh; [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub >> ~/.ssh/authorized_keys; chmod 600 ~/.ssh/authorized_keys; chmod go-w ~
sudo systemctl start ssh; ssh-keyscan -H "$addr" >> ~/.ssh/known_hosts 2>/dev/null
sudo sysctl -qw net.ipv4.conf.all.rp_filter=2
sudo iptables -I FORWARD -s 10.64.0.0/10 -j ACCEPT
sudo iptables -I FORWARD -d 10.64.0.0/10 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
cd "$out"
curl -fsSLO "$base/releases/$version/virtax-install-linux-x86_64"; curl -fsSLO "$base/releases/$version/SHA256SUMS"
grep ' virtax-install-linux-x86_64$' SHA256SUMS | sha256sum -c --quiet
install -m 755 virtax-install-linux-x86_64 virtax-install
./virtax-install init --example single-node >/dev/null
sed -i "s/^version = \"latest\"/version = \"$version\"/; s/ubuntu@192\.0\.2\.10/$USER@$addr/; s/192\.0\.2\.10/$addr/g; s/^outside = .*/outside = \"$card\"/; s/^size = \"64GiB\"/size = \"${pool}GiB\"/" cluster.toml
./virtax-install up cluster.toml > install.log 2>&1 || { tail -30 install.log; exit 1; }
curl -fsSL "$base/install-vx.sh" | VIRTAX_VERSION=$version sh >/dev/null
export PATH="$HOME/.local/bin:$PATH" VIRTAX_API=$addr; VIRTAX_API_KEY=$(cat .virtax-state/api-key); export VIRTAX_API_KEY
[ -z "${GITHUB_ACTIONS:-}" ] || echo "::add-mask::$VIRTAX_API_KEY"

echo "== the host service"
store=$(printf '%s' "$VIRTAX_API_KEY" | vx secret store create --name tributary --secret key=- --json | jq -r .id)
cat >> cluster.toml <<TOML

[[cluster.host_services]]
name = "tributary"
at = "$service"
image = "$addr:5000/service:1"
command = ["/node", "/var/lib/virtax/services/host/tributary/files/service.mjs"]
variables = { VIRTAX_API = "$addr", VIRTAX_API_KEY = { store = "$store", name = "key" } }
TOML
./virtax-install up cluster.toml > install-2.log 2>&1 || { tail -30 install-2.log; exit 1; }
log=/var/lib/virtax/services/host/tributary/log
trap 'code=$?; [ $code = 0 ] || { echo "== the host service said"; sudo tail -n 20 $log || true; }' EXIT
up=; for _ in $(seq 60); do curl -s -m 2 -o /dev/null "http://$service/" && { up=1; break; }; sleep 1; done
[ -n "$up" ] || { echo "the host service does not answer"; exit 1; }

echo "== the pool before"; vx cluster pool
echo "== $rounds rounds of machine_fork($copies)"
net=$(vx network create --name tributary --json | jq -r .id)
# virtax fetches a disk from a private address only for a registry it keeps a credential for; this one asks for none
credential=$(printf none | vx registry-credential create "$addr:5000" --username none --password-stdin --name here --json | jq -r .id)
boot=$(vx disk from-image "$addr:5000/guest:1" --credentials "$credential" --name guest --json | jq -r .id); vx disk wait "$boot"
machine=$(timeout 60 vx machine create "$boot" --name original --cpus 1 --memory 256M --net "eth0=$net" --wait --json -- /bin/fork "$service" "$rounds" "$copies" | jq -r .id)
for _ in $(seq "${WAIT:-150}"); do
  [ "$(sudo grep -c '"failed"' $log || true)" -ge 3 ] && break
  [ "$(sudo grep -c '"round"' $log || true)" -ge "$rounds" ] && break; sleep 1
done
sleep 2
sudo cat $log > service.log; timeout 20 vx machine logs "$machine" > original.log 2>&1 || true
grep '"right"' service.log > rounds.jsonl || true
echo "== the pool after the last round, and 20 s later"; vx cluster pool; sleep 20; vx cluster pool
jq -r '"round \(.round): right \(.right), all back in \(.back_ms) ms, each \(.each_ms), \(.steps)"' rounds.jsonl
grep -v '"right"' service.log | tail -20 || true
cat original.log
jq -s --argjson rounds "$rounds" --argjson copies "$copies" --argjson limit "$limit_ms" --arg version "$version" --arg kernel "$(uname -r)" --arg cpu "$(lscpu | sed -n 's/^Model name: *//p')" '
  (map(.back_ms) | sort) as $t | {virtax: $version, kernel: $kernel, processor: $cpu, asked: $rounds, copies: $copies, complete: length,
  right: (map(select(.right)) | length), one_original: (map(.original) | unique | length == 1),
  within_limit: (map(select(.back_ms <= $limit)) | length), limit_ms: $limit,
  back_ms: {min: $t[0], median: $t[(length / 2 | floor)], max: $t[-1]}} |
  .passed = (.right == $rounds and .within_limit == $rounds and .one_original)' rounds.jsonl | tee summary.json
[ "$(vx machine get "$machine" --json | jq -r .phase)" = running ]
jq -e .passed summary.json >/dev/null && echo PASSED || { echo "NOT PASSED"; exit 1; }
