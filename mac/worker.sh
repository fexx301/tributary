#!/bin/sh
# Runs on each worker, then restart it: two ways round what a machine inside a server on a Mac runs into.
# - cmo/: KVM ends a machine whose cache maintenance faults on virtax's read-only boot files.
# - macOS ends the whole server when a machine in it ends an interrupt (EmulatedVgic, report_fixme_and_trap): KVM can
#   trap the machine's interrupt registers and emulate them itself, so that macOS never sees them.
set -e
cd ~/cmo && make -s -C "/lib/modules/$(uname -r)/build" M="$PWD" modules
sudo install -D -m 644 cmo_skip.ko "/lib/modules/$(uname -r)/updates/cmo_skip.ko"
sudo depmod
echo cmo_skip | sudo tee /etc/modules-load.d/cmo_skip.conf >/dev/null
echo 'GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX kvm-arm.vgic_v3_group0_trap=1 kvm-arm.vgic_v3_group1_trap=1 kvm-arm.vgic_v3_common_trap=1"' \
  | sudo tee /etc/default/grub.d/99-vgic.cfg >/dev/null
sudo update-grub 2>/dev/null
