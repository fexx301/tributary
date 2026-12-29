#!/usr/bin/env bash
# build.sh DIRECTORY: builds Linux 6.18.66 with the M12 driver in it, and the evaluator, from source. Nothing is loaded into this
# machine: live.py boots the result in a virtual one. Needs curl, make, gcc, flex, bison, bc, libelf-dev, libssl-dev and musl-tools.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
version=6.18.66
sum=ec20b4abccab56c0656ae93aa869d650b3436edb6a88cf557b66fb44911811a9
mkdir -p "$1"; cd "$1"

[ -f "linux-$version.tar.xz" ] || curl -fsSL --retry 3 "https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-$version.tar.xz" -o "linux-$version.tar.xz"
echo "$sum  linux-$version.tar.xz" | sha256sum -c --quiet
rm -rf "linux-$version"; tar -xf "linux-$version.tar.xz"

musl-gcc -Os -s -static -fno-asynchronous-unwind-tables -fno-unwind-tables -ffunction-sections -fdata-sections \
  -Wl,--gc-sections -Wl,--build-id=none -Wl,-z,max-page-size=4096 -Wall -Werror "$here/m12/eval/eval.c" -o eval

cd "linux-$version"
mkdir fs/tributary_stable
cp "$here/m12/fs/tributary_stable.c" "$here/m12/fs/tributary_stable_uapi.h" fs/tributary_stable/
printf 'obj-y := tributary_stable.o\nccflags-y := -Wall -Werror\n' > fs/tributary_stable/Makefile
echo 'obj-y += tributary_stable/' >> fs/Makefile

# The smallest kernel, and then what Python, FUSE, the block trace and a virtual machine's devices need
want=(64BIT SMP PRINTK MULTIUSER FUTEX EPOLL EVENTFD SIGNALFD TIMERFD POSIX_TIMERS SHMEM AIO ADVISE_SYSCALLS MEMBARRIER
  FILE_LOCKING BINFMT_ELF BINFMT_SCRIPT PROC_FS PROC_SYSCTL SYSFS DEVTMPFS TMPFS FUSE_FS BLOCK BLK_DEV BLK_DEV_LOOP
  NET UNIX INET PCI VIRTIO_MENU VIRTIO_PCI VIRTIO_BLK NETWORK_FILESYSTEMS NET_9P NET_9P_VIRTIO 9P_FS
  TTY CRYPTO CRYPTO_SHA256 FTRACE ENABLE_DEFAULT_TRACERS)
case $(uname -m) in
  x86_64) want+=(ACPI SERIAL_8250 SERIAL_8250_CONSOLE HYPERVISOR_GUEST PARAVIRT KVM_GUEST); image=arch/x86/boot/bzImage ;;
  aarch64) want+=(PCI_HOST_GENERIC SERIAL_AMBA_PL011 SERIAL_AMBA_PL011_CONSOLE); image=arch/arm64/boot/Image ;;
esac
make -s tinyconfig
for option in "${want[@]}"; do scripts/config -e "$option"; done
make -s olddefconfig
for option in "${want[@]}"; do grep -q "^CONFIG_$option=y" .config || { echo "Linux dropped CONFIG_$option"; exit 1; }; done
make -s -j"$(nproc)" "$(basename "$image")"
cp "$image" ../kernel
