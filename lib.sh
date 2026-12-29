# shellcheck shell=bash
# What the one-server and the two-server tests share. Source it from the repository's root.
service=10.64.255.200 rounds=${ROUNDS:-20} copies=${COPIES:-4} limit_ms=${LIMIT_MS:-2000}
tag=$(cat host/service.mjs package-lock.json | sha256sum | cut -c1-12) # a worker starts its host service again only for an image of another name

images() { # images REGISTRY: the service with its node and SDK, and the guest program
  npm ci --silent && npm test --silent
  mkdir -p build && cp -r host/service.mjs node_modules build/ # whole: the SDK reads its .proto files as it runs
  gcc -O2 -static -Wall -o build/fork guest/fork.c
  cp "$(command -v node)" build/node
  printf 'FROM scratch\nCOPY node service.mjs /\nCOPY node_modules /node_modules\nENTRYPOINT ["/node"]\n' \
    | sudo docker build -q -t "$1/service:$tag" -f - build >/dev/null
  printf 'FROM busybox:1.37\nCOPY fork /bin/fork\n' | sudo docker build -q -t "$1/guest:1" -f - build >/dev/null
  sudo docker push -q "$1/service:$tag"
  sudo docker push -q "$1/guest:1"
}

service_toml() { # service_toml REGISTRY API: the host service's part of cluster.toml; the key goes into a secret store
  local store
  store=$(printf '%s' "$VIRTAX_API_KEY" | vx secret store create --name tributary --secret key=- --json | jq -r .id)
  cat <<TOML

[[cluster.host_services]]
name = "tributary"
at = "$service"
image = "$1/service:$tag"
command = ["/node", "/var/lib/virtax/services/host/tributary/files/service.mjs"]
variables = { VIRTAX_API = "$2", VIRTAX_API_KEY = { store = "$store", name = "key" } }
TOML
}

serve() { # serve REGISTRY API DIRECTORY: puts the host service, or its new image, into that directory's cluster and waits for up
  if grep -q host_services "$3/cluster.toml"; then
    sed -i "s#^image = \"$1/service:.*#image = \"$1/service:$tag\"#" "$3/cluster.toml"
  else
    service_toml "$1" "$2" >>"$3/cluster.toml"
  fi
  (cd "$3" && ./virtax-install up cluster.toml >install-2.log 2>&1) || {
    tail -30 "$3/install-2.log"
    return 1
  }
}

leave() { # leave MACHINE...: takes them away. Since virtax 0.1.25 a worker promises no more memory than it has, so what a test leaves is missing in the next
  local m
  for m in "$@"; do
    timeout 60 vx machine stop "$m" --force --wait >/dev/null 2>&1 || true
    timeout 60 vx machine remove "$m" --disks all >/dev/null 2>&1 || true
  done
}

run() { # run REGISTRY ARCHITECTURE ELSEWHERE COMMAND...: the calls, and the pass rule. COMMAND runs on the original's worker
  local registry=$1 architecture=$2 elsewhere=$3 log=/var/lib/virtax/services/host/tributary/log net credential boot machine skip
  shift 3
  echo "== $rounds rounds of machine_fork($copies)"
  net=$(vx network create --name tributary --json | jq -r .id)
  # virtax fetches a disk from a private address only for a registry it keeps a credential for; this one asks for none
  credential=$(printf none | vx registry-credential create "$registry" --username none --password-stdin --name here --json | jq -r .id)
  boot=$(vx disk from-image "$registry/guest:1" --architecture "$architecture" --credentials "$credential" --name guest --json | jq -r .id)
  vx disk wait "$boot"
  skip=$("$@" sudo cat $log 2>/dev/null | wc -l) # what other programs did before is not this test's
  # shellcheck disable=SC2086
  machine=$(timeout 60 vx machine create "$boot" --name original ${ORIGINAL_ON:+--on $ORIGINAL_ON} --cpus 1 \
    --memory 256M --net "eth0=$net" --wait --json -- /bin/fork "$service" "$rounds" "$copies" \
    | jq -r .id)
  for _ in $(seq "${WAIT:-150}"); do
    "$@" sudo cat $log | tail -n +$((skip + 1)) >service.log
    [ "$(grep -c '"failed"' service.log || true)" -ge 3 ] && break
    [ "$(grep -c '"right"' service.log || true)" -ge "$rounds" ] && break
    sleep 1
  done
  timeout 20 vx machine logs "$machine" >original.log 2>&1 || true
  grep '"right"' service.log >rounds.jsonl || true
  echo "== the pool after"
  vx cluster pool
  jq -r '"round \(.round): right \(.right), all back in \(.back_ms) ms, all merged in \(.merged_ms) ms, \(.elsewhere) elsewhere, \(.steps)"' \
    rounds.jsonl
  grep -v '"right"' service.log | tail -20 || true
  cat original.log
  jq -s --argjson rounds "$rounds" --argjson copies "$copies" --argjson limit "$limit_ms" --argjson elsewhere "$elsewhere" \
    --arg version "$version" --arg kernel "$(uname -r)" '
    def spread: sort | {min: .[0], median: .[(length / 2 | floor)], max: .[-1]};
    {virtax: $version, kernel: $kernel, asked: $rounds, copies: $copies, complete: length, right: (map(select(.right)) | length),
     one_original: (map(.original) | unique | length == 1), elsewhere_each: (map(.elsewhere) | unique),
     within_limit: (map(select(.back_ms <= $limit)) | length), limit_ms: $limit, back_ms: (map(.back_ms) | spread), merged_ms: (map(.merged_ms) | spread)} |
    .passed = (.right == $rounds and .within_limit == $rounds and .one_original and .elsewhere_each == [$elsewhere])' rounds.jsonl | tee summary.json
  [ "$(vx machine get "$machine" --json | jq -r .phase)" = running ]
  jq -e .passed summary.json >/dev/null && echo PASSED || {
    echo "NOT PASSED"
    return 1
  }
}
