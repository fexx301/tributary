#!/bin/bash
# heir-attacks.sh WHAT: one attack on a program that is to outlive its own server: regions, stopped, killed, paused, network or twice.
# Or long: nothing happens to it, and nothing may pile up or stay.
# Runs on ctl of a cluster of two workers, on an image heir:1 made from speed.sh's with test/hundred.c built into it as /hundred.
cd "$(dirname "$0")"
. ./lib.sh
. ~/v/env
R=${REGISTRY:-10.20.0.201:5000}
what=$1
S1=ubuntu@10.20.0.202 S2=ubuntu@10.20.0.203
from=$(date +%s)
at() { echo "  $(($(date +%s) - from)) s: $*"; }
net=$(vx network create --name "a$RANDOM" --json | jq -r .id)
credential=$(printf none | vx registry-credential create "$R" --username none --password-stdin --name "a$RANDOM" --json | jq -r .id)
boot=$(vx disk from-image "$R/heir:1" --architecture "${ARCHITECTURE:-arm64}" --credentials "$credential" --json | jq -r .id)
vx disk wait "$boot" >/dev/null 2>&1
lib="LD_PRELOAD=/tributary.so LD_BIND_NOW=1 TRIBUTARY=${COPIES:-2} TRIBUTARY_SERVICE=$service TRIBUTARY_HEIR=1 TRIBUTARY_ALWAYS=1 TRIBUTARY_STATS=1 TRIBUTARY_LIMIT=250"
case $what in
  regions | long) program="/hundred ${ROUNDS:-30}" want=$(build/hundred "${ROUNDS:-30}") ;;
  *)
    program="/XSBench -t 4 -m event -s small -G nuclide -l ${LOOKUPS:-20000000}" want="Verification checksum: $(build/XSBench -t 6 -m event -s small -G nuclide -l ${LOOKUPS:-20000000} | sed -n "s/^Verification checksum: *\([0-9]*\).*/\1/p")"
    at "alone: $want"
    ;;
esac
m=$(timeout 90 vx machine create "$boot" --name program --on worker-0 --cpus 4 --memory 2G --net "eth0=$net" \
  --wait --json -- /bin/sh \
  -c "cd /tmp; env KMP_AFFINITY=disabled OMP_NUM_THREADS=4 HOME=/tmp $lib LD_LIBRARY_PATH=/l /l/loader $program 2>&1; echo ENDED; sleep 1000000" \
  | jq -r .id)
trap 'leave "$m" ${one:+"$one"} ${h:+"$h"}' EXIT
at "runs in $m"
list() { timeout 10 vx machine list --json; }
heirs() { list | jq -r '.machines[] | select(.name | test("-heir-[0-9]+-of-")) | "\(.id) \(.on) \(.phase)"'; }
said() { timeout 10 vx machine logs "$1" 2>/dev/null | tr '\r' '\n'; }
copy() {
  for _ in $(seq 100); do
    list | jq -e --arg w "$1" '.machines[] | select((.name | test("-copy-")) and .on == $w and .phase == "running")' >/dev/null && return
    sleep 0.3
  done
  echo "NOT TESTED: no copy on $1"
  exit 2
}
heir() {
  for _ in $(seq "${1:-60}"); do
    h=$(heirs | grep -v "^${2:-none}" | head -1)
    [ -n "$h" ] && {
      at "heir $h"
      h=${h%% *}
      return
    }
    sleep 1
  done
  h=
  return 1
}
ended() {
  for _ in $(seq "${2:-120}"); do
    said "$1" | grep -q ENDED && return
    sleep 1
  done
  return 1
}
power_cut() {
  b=$(timeout 5 ssh -n "$1" cat /proc/sys/kernel/random/boot_id)
  timeout 8 ssh -n -o ServerAliveInterval=1 -o \
    ServerAliveCountMax=1 "$1" 'sudo sh -c "echo 1 > /proc/sys/kernel/sysrq; echo b > /proc/sysrq-trigger"' >/dev/null 2>&1
  [ "$(timeout 5 ssh -n -o ConnectTimeout=3 "$1" cat /proc/sys/kernel/random/boot_id 2>/dev/null)" != "$b" ] && at "cut the power of $1" || {
    echo "NOT TESTED: no power cut"
    exit 2
  }
}
right() {
  ended "$1" "$2" || {
    at "no end in time"
    said "$1" | grep tributary | tail -3 | cut -c1-200
  }
  got=$(said "$1" | grep -F "$want" | head -1)
  at "said: ${got:-nothing like: $want}"
  [ -n "$got" ]
}
verdict() {
  local rc=$1
  shift
  if [ "$rc" = 0 ]; then echo "ok   $what: $*"; else
    echo "FAIL $what: $*"
    heirs
    list | jq -r '.machines[] | "\(.name) \(.phase) \(.wanted) \(.on)"' | cut -c1-120
    exit 1
  fi
}
case $what in
  regions)
    for _ in $(seq 60); do
      [ "$(said "$m" | grep -c ': merged')" -ge 6 ] && break
      sleep 0.5
    done
    sleep "${WAIT:-0}"
    said "$m" | grep -q ENDED && {
      echo "NOT TESTED: it had ended"
      exit 2
    }
    at "$(said "$m" | grep -c ': merged') regions merged"
    power_cut $S1
    heir 90 && right "$h" 250
    rc=$?
    verdict $rc "after the cut the new one merged $(said "$h" | grep -c ': merged') regions in all, $(said "$h" | grep -c 'ran here') at home"
    ;;
  long)
    right "$m" 400
    rc=$?
    n=$(said "$m" | grep -c ': merged')
    [ "$n" = "${ROUNDS:-30}" ] || rc=1
    sleep 60
    left=$(list | jq '[.machines[] | select(.name | test("-copy-"))] | length')
    [ "$left" = 0 ] || rc=1
    verdict $rc "$n regions merged, $(said "$m" | grep -c 'ran here') at home; copies left a minute later: $left"
    ;;
  stopped)
    copy worker-1
    sleep 2
    vx machine stop "$m" --force --wait >/dev/null 2>&1
    at "stopped by its user"
    ! heir 75
    rc=$?
    left=$(list | jq '[.machines[] | select(.name | test("-copy-"))] | length')
    [ "$left" = 0 ] || rc=1
    verdict $rc "nobody made it again; copies left: $left"
    ;;
  killed)
    copy worker-1
    sleep 2
    timeout 10 vx machine exec "$m" --no-terminal -- sh -c 'kill -9 $(pidof loader || pgrep -f XSBench)'
    at "the program killed in its machine"
    ! heir 75
    rc=$?
    left=$(list | jq '[.machines[] | select(.name | test("-copy-"))] | length')
    [ "$left" = 0 ] || rc=1
    verdict $rc "nobody made it again; copies left: $left"
    ;;
  paused)
    copy worker-1
    sleep 2
    vx machine pause "$m" --wait >/dev/null 2>&1
    at "paused"
    ! heir 40
    r=$?
    vx machine resume "$m" --wait >/dev/null 2>&1 || vx machine start "$m" >/dev/null 2>&1
    at "goes on"
    [ $r = 0 ] && right "$m" 150 && [ -z "$(heirs)" ]
    rc=$?
    verdict $rc "the same machine ended it: $(said "$m" | grep -c 'started again') copies started again"
    ;;
  network)
    copy worker-1
    sleep 2
    ssh -n $S1 'd=$(ip -o route get 10.20.0.201 | sed "s/.* dev \([^ ]*\).*/\1/"); sudo systemd-run --quiet sh -c "ip link set $d down; sleep 50; ip link set $d up"'
    at "no network for 50 s"
    heir 90
    if [ -n "$h" ]; then
      right "$h" 200
      r=$?
      sleep 45
      [ $r = 0 ] && [ "$(vx machine get "$m" --json | jq -r .phase)" = stopped ]
      rc=$?
      verdict $rc "one new original, the old one is $(vx machine get "$m" --json | jq -r .phase)"
    else
      right "$m" 200
      rc=$?
      verdict $rc "the same machine ended it"
    fi
    ;;
  twice)
    copy worker-1
    sleep 2
    power_cut $S1
    heir 90 || verdict 1 "no first heir"
    one=$h
    on=$(list | jq -r --arg h "$one" '.machines[] | select(.id == $h) | .on')
    at "it is on $on"
    for _ in $(seq 240); do
      found=$(list \
        | jq -r --arg h "$one" --arg on "$on" '[.machines[] | select((.name | test("-copy-.*-of-" + $h)) and .on != $on and .on != null and .phase == "running")] | length')
      [ "${found:-0}" -gt 0 ] && break
      said "$one" | grep -q ENDED && {
        echo "NOT TESTED: it had ended"
        exit 2
      }
      sleep 0.5
    done
    [ "${found:-0}" -gt 0 ] || {
      echo "NOT TESTED: no copy of the first heir on another server"
      exit 2
    }
    sleep 1
    power_cut "ubuntu@10.20.0.20$((${on#worker-} + 2))"
    heir 90 "$one" && right "$h" 200
    rc=$?
    verdict $rc "after two cuts"
    ;;
esac
