#!/bin/sh
# disk.sh NAME SIZE: a disk for one server from base.raw, and the seed that names it and lets our key in.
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
rm -f "$1.iso"; hdiutil makehybrid -quiet -iso -joliet -default-volume-name cidata -o "$1.iso" "seed-$1"
