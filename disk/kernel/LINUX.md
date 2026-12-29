# Rebuilding the native prototypes

Use the [offline checks](README.md#replay-it) to inspect the results on a laptop. These notes are for a disposable x86-64 Linux builder and isolated guest VMs. The drivers are experimental. Do not load them on your workstation, a shared worker or the Docker host. The capture records describe dedicated lab infrastructure. The repository does not provision a cluster or include credentials. To build and boot the driver without virtax, use [build.sh and live.py](README.md#run-it-live).

## The two drivers

| | M11 | M12 |
| --- | --- | --- |
| Branch guests | [External module](m11/fs/) | [External module](m12/fs/) with updated build ID |
| Consumer | Stock virtax OCI kernel plus external module | Custom Linux EFI kernel with the same driver built in |
| Native volume | Secondary, mounted after boot | Application root mounted by Linux |
| Mapping policy | Reject file mappings | Permit private mappings only on a cached, strictly validated, read-only mount |

Both versions register the same filesystem type. Use separate guests. Both use the original 4 KiB [v1 block format](../stable/layout.py). The two source trees preserve the actual source versions so you can compare the change with `diff -u kernel/m11/fs/tributary_stable.c kernel/m12/fs/tributary_stable.c` from `disk/`.

## Build the guest module

Start in `disk/` with Docker, Git, Bash and the Linux build prerequisites for [virtax 0.1.21](https://github.com/boxd-sh/virtax/tree/v0.1.21/guest/linux). Use its matching toolchain, configuration and generated `Module.symvers`.

```bash
set -eu
lab=$(mktemp -d)
git clone --depth 1 --branch v0.1.21 https://github.com/boxd-sh/virtax.git "$lab/virtax"
builder="$lab/virtax/guest/linux"
"$builder/build" "$lab/build" x86-64
tag="virtax-guest-linux-builder:$(sha256sum < "$builder/builder/Dockerfile" | cut -c1-16)"
for rev in m11 m12; do
  cp -R "kernel/$rev/fs" "$lab/$rev"
  docker run --rm --network none --user "$(id -u):$(id -g)" \
    -e HOME=/tmp -e KBUILD_BUILD_USER=virtax -e KBUILD_BUILD_HOST=virtax \
    -v "$lab:$lab" -w "$lab/$rev" "$tag" \
    make -C "$lab/build/linux-6.18.66" M="$lab/$rev" modules
done
```

The pinned stock bzImage SHA-256 is `272533abfd9e03c438644331abd9390ddfda771116cf53d9ecd40c7c2d48ce50`. Verify the release and the module version in the guest. Stop if they differ. The M12 capture renamed its external module to `tributary_stable_m12.ko` for packaging. The native client boots used the built-in driver.

## Build the M12 root experiment

The evaluator uses a small arithmetic language so the executable fits one slot. The recorded binary was 33,864 bytes. With musl-tools and Python 3.12+ installed, use the same builder shell.

```bash
musl-gcc -Os -s -static -fno-asynchronous-unwind-tables -fno-unwind-tables \
  -ffunction-sections -fdata-sections -Wl,--gc-sections -Wl,--build-id=none \
  -Wall -Werror kernel/m12/eval/eval.c -o "$lab/eval"
test "$(stat -c%s "$lab/eval")" -le 61440
python3 -B -c 'from pathlib import Path
from kernel.m12.tests.probe_step2 import build_probe_image
import sys
print(build_probe_image(Path(sys.argv[1]), Path(sys.argv[2])))' "$lab/eval" "$lab/probe.img"
python3 -B -m stable.cli inspect "$lab/probe.img"
```

The probe image contains a formula and configuration that yield 25. It checks execution from the format. Only the live branch runs test merging.

For the recorded EFI route, we used a copy of the pinned Linux source tree, added the M12 driver and its UAPI header under `fs/tributary_stable/`, and wired this directory into the parent `fs/Makefile` and `fs/Kconfig`. The driver configuration is a boolean depending on `BLOCK` and selecting `CRYPTO_SHA256`. Its in-tree Makefile builds `tributary_stable.o` when `CONFIG_TRIBUTARY_STABLE=y`. The supplied external Kbuild files are for the module build only.

Extract the exact [recorded configuration changes](../evidence/m12.tar.xz) and EFI directory listing with

```sh
tar -xOf evidence/m12.tar.xz m12-live-001/evidence/custom_kernel_config.diff
tar -xOf evidence/m12.tar.xz m12-live-001/evidence/esp_contents.txt
```

The custom kernel used `CONFIG_CMDLINE_OVERRIDE=y`, `root=/dev/vdb`, `ro`, `rootfstype=tributary_stable`, the fixed directory policy in the diff and `init=/srv/app/eval`. After `olddefconfig`, verify that the driver is built in. Build the EFI-stub bzImage and put it at `/EFI/BOOT/BOOTX64.EFI` on a 40 MiB EFI system disk. Attach it first and the 64 MiB native root second in the disposable EFI guest. Compare the console with the [recorded startup](../evidence/native-root.log). The stock OCI attempt timed out. Only the custom kernel path passed the native-root check.

## Benchmark and merge code

The matched [guest harness](m12/tests/guest_suite.py) uses loop devices and tmpfs inside a dedicated guest. Its whole-run timings include process startup, mount and seal. It needs root inside that disposable guest, a matching M11 module, Python, pyfuse3, Trio, fuse3, e2fsprogs and enough tmpfs space. Do not invoke the guest harness as part of a laptop replay. The [published analyzer](m12/tools/bench.py) checks recorded samples without mounting anything.

The [M11 controller](m11/tools/controller.py) records and seals observations. The [M12 capture](../capture/m12/live.mjs.md) shows the actual branch operations, controller merge, frozen disk readbacks and EFI boot specification. The controller does the merge in userspace. Kernel code records the accesses. No kernel patch to virtax itself is needed to replay the results.

## Licenses

The filesystem modules, probe and kernel headers are [GPL-2.0-only](GPL-2.0-only.txt). Userspace code is [MIT](../../LICENSE). The recorded static evaluator uses [musl](../machine/m10/MUSL-COPYRIGHT.txt).
