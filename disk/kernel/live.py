#!/usr/bin/env python3
"""Run the M12 driver live: the guest suite on new random pairs, one merge, and a boot from the merged volume.

    disk/kernel/build.sh DIRECTORY
    sudo python3 -B disk/kernel/live.py DIRECTORY [--pairs N] [--seed N]

The driver runs only in the virtual machines that this starts. The first one sees the files of this computer and cannot
write them, so Python 3.12, pyfuse3 and Trio have to be installed here. The suite keeps many volumes in memory, up to 10 GB.
The other machines have nothing but the volume they boot from.
"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import platform
import random
import re
import shutil
import subprocess
import sys
import traceback

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))

from device import require
from stable import layout
from stable.recorder import StableVolume

DIRS = "app:dev:etc/tributary:proc:srv/app:sys"
LEFT = "printf 'x * f + 1\\n' > srv/app/calc.expr"
RIGHT = "printf 'input=6\\nfactor=4\\nlabel=right\\n' > etc/tributary/factor.conf"
ANSWERS = {"base": 12, "left": 13, "right": 24, "merged": 25}
POWER_OFF = 0x4321FEDC


def base_volume(evaluator: bytes) -> bytes:
    image = layout.init_image()
    volume = StableVolume(image, tracked=False)
    for name, data, mode in (
        ("srv/app/eval", evaluator, 0o755),
        ("srv/app/manifest.txt", b"module=calc\n", 0o644),
        ("srv/app/calc.expr", b"x * f\n", 0o644),
        ("etc/tributary/factor.conf", b"input=6\nfactor=2\nlabel=base\n", 0o644),
    ):
        volume.write_file(name, data, mode=mode, uid=0, gid=0)
    return bytes(image)


def guest(work: str, seed: int, pairs: int) -> None:
    """PID 1 of the first machine. What it writes goes to its memory, or to the one directory it shares with the host."""
    os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", PYTHONPATH=sys.path[0])
    out = Path("/tmp/out")
    try:
        for kind, at in (("proc", "/proc"), ("sysfs", "/sys"), ("devtmpfs", "/dev"), ("tmpfs", "/tmp"), ("tmpfs", "/run")):
            subprocess.run(["mount", "-t", kind, kind, at], check=True)
        for at in ("/dev/shm", out):
            os.makedirs(at)
        subprocess.run(["mount", "-t", "tmpfs", "-o", "size=80%", "tmpfs", "/dev/shm"], check=True)
        subprocess.run(["mount", "-t", "9p", "-o", "trans=virtio,version=9p2000.L", "out", str(out)], check=True)

        from kernel.m12.tests import guest_suite as suite
        suite.run_m11_1(out / "matrix")
        suite.run_m11_2(out / "matrix")
        suite.run_m11_3(out / "matrix", seed=seed, total_pairs=pairs)

        def edit(script):
            return lambda mountpoint: subprocess.run(["sh", "-eu", "-c", script], cwd=mountpoint, check=True)

        base = base_volume((out / "eval").read_bytes())
        pair = suite._run_native_pair(base, DIRS.split(":"), edit(LEFT), edit(RIGHT), work_dir=Path("/dev/shm/arithmetic"))
        require(pair["merged_bytes"] is not None, f"the merge was refused: {pair['comparisons']['candidate']}")
        for name, image in (("base", base), ("left", pair["left_bytes"]), ("right", pair["right_bytes"]),
                            ("merged", pair["merged_bytes"])):
            (out / f"{name}.img").write_bytes(image)
        (out / "done").write_text("yes\n")
    except BaseException:
        traceback.print_exc()
    os.sync()
    ctypes.CDLL(None).reboot(POWER_OFF)


def machine(work: Path, append: str, *devices: str, timeout: int) -> str:
    """Boot the kernel once, wait until the machine is off, and return its console."""
    x86 = platform.machine() == "x86_64"
    kvm = os.access("/dev/kvm", os.R_OK | os.W_OK)
    command = ["qemu-system-x86_64" if x86 else "qemu-system-aarch64", "-display", "none", "-serial", "stdio", "-no-reboot",
               "-m", "10G", "-smp", "2", *([] if x86 else ["-machine", "virt"]),
               *(["-accel", "kvm", "-cpu", "host"] if kvm else ["-accel", "tcg", "-cpu", "max" if x86 else "cortex-a72"]),
               "-kernel", str(work / "kernel"), "-append", f"console={'ttyS0' if x86 else 'ttyAMA0'} panic=-1 {append}", *devices]
    return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                          timeout=timeout, check=True).stdout.replace("\r", "")


def boot(work: Path, name: str) -> int:
    """Start a machine whose only disk is this volume, mounted as / with the evaluator on it as PID 1."""
    console = machine(work, "root=/dev/vda rootwait ro rootfstype=tributary_stable "
                      f"rootflags=mode=cached,validate=strict,dirs={DIRS},epoch_id=live init=/srv/app/eval",
                      "-drive", f"file={work / name}.img,format=raw,if=virtio,readonly=on", timeout=300)
    found = re.search(r"M12_BOOT_RECORD_BEGIN\n(.*?)\nM12_BOOT_RECORD_END", console, re.S)
    require(found and "VFS: Mounted root (tributary_stable filesystem) readonly" in console,
            f"{name} did not boot from its own volume:\n{console[-2500:]}")
    record = json.loads(found[1])
    require(record["pid"] == 1 and record["root_fs_magic_is_trib"] and record["exe_dev"] == record["root_dev"]
            and record["ro_enforced"] and record["shared_mmap_refused"] and record["app_ok"], f"{name}: {record}")
    return record["app_result"]["result"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path, help="where build.sh put the kernel and the evaluator")
    parser.add_argument("--pairs", type=int, default=100)
    parser.add_argument("--seed", type=int, default=random.randrange(1 << 31), help="new pairs each time unless given")
    args = parser.parse_args()
    work = args.directory.resolve()
    shutil.rmtree(work / "matrix", ignore_errors=True)
    for name in ("done", *(f"{name}.img" for name in ANSWERS)):
        (work / name).unlink(missing_ok=True)

    print(f"Linux 6.18.66 with the driver from source, {args.pairs} pairs from seed {args.seed}", flush=True)
    console = machine(work, "root=host rootfstype=9p rootflags=trans=virtio,version=9p2000.L,cache=loose,msize=262144 ro "
                      f"init={Path(sys.executable).resolve()} -- -B {HERE} --guest {work} {args.seed} {args.pairs}",
                      "-virtfs", "local,path=/,mount_tag=host,security_model=none,readonly=on,multidevs=remap",
                      "-virtfs", f"local,path={work},mount_tag=out,security_model=none", timeout=3000)
    require((work / "done").is_file(), "the first machine did not finish:\n" + console[-6000:])

    from kernel.m11.tests.matrix import verify_matrix_run
    matrix = verify_matrix_run(work / "matrix", seed=args.seed, total_pairs=args.pairs)
    require(matrix["gate_passed"], f"the matrix failed: {matrix}")
    print(f"  {matrix['accepted']} merged as in both serial orders, {matrix['refused']} refused for the reason predicted")

    duty = json.loads((work / "matrix/hand_cases.json").read_text())["cases"]["cached_write_skew_negative_control"]
    below = duty["unsafe_prewarmed_comparisons"]["block_io_below_fs"]
    require(below["left_io_read_ranges"] == below["right_io_read_ranges"] == [] and below["naive_would_admit"]
            and duty["native_vfs_caught_b_read_in_left"] and duty["native_vfs_caught_a_read_in_right"], f"cached reads: {duty}")
    print("  cached reads: the block device saw none and would have merged both duties to 0. The filesystem saw them")

    answers = {name: boot(work, name) for name in ANSWERS}
    require(answers == ANSWERS, f"wrong answers: {answers}")
    print("  booted as /: " + ", ".join(f"{name} {answer}" for name, answer in answers.items()))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--guest"]:
        guest(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    else:
        main()
