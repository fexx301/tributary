#!/bin/sh
# disk.sh NAME SIZE MAC ADDRESS: a disk for one server from base.raw, and the seed that names it, gives it a fixed
# address on the Mac's 192.168.64.0/24 (a server asks for two as it boots, and drops the first) and lets our key in.
set -e
[ -f key ] || ssh-keygen -q -t ed25519 -N '' -C tributary -f key
cp -c base.raw "$1.raw"; truncate -s "$2" "$1.raw"
mkdir -p "seed-$1"; echo "instance-id: $1-$(date +%s)
local-hostname: $1" > "seed-$1/meta-data"
cat > "seed-$1/user-data" <<YAML
#cloud-config
ssh_authorized_keys: ["$(cat key.pub)"]
write_files: [{path: /etc/sysctl.d/61-rp.conf, content: "net.ipv4.conf.all.rp_filter = 2\n"}]
runcmd: [sysctl -p /etc/sysctl.d/61-rp.conf]
YAML
cat > "seed-$1/network-config" <<YAML
version: 2
ethernets:
  lan:
    match: {macaddress: "$3"}
    addresses: [$4/24]
    routes: [{to: default, via: 192.168.64.1}]
    nameservers: {addresses: [1.1.1.1, 8.8.8.8]}
  between:
    match: {macaddress: "$(echo "$3" | sed 's/..:\(..\)$/01:\1/')"}
    addresses: [10.20.0.${4##*.}/24]
YAML
rm -f "$1.iso"; hdiutil makehybrid -quiet -iso -joliet -default-volume-name cidata -o "$1.iso" "seed-$1"
