#!/usr/bin/env python3
"""M12.2 Step 2 in-guest test:
1. Build a 64 MiB v1 image containing the static < 60 KiB `/srv/app/eval` binary + expression + config.
2. Execute `/srv/app/eval` directly from a native read-only `tributary_stable` mount (verifying
   RO-only private mmap works, root magic == 0x54524942, exe_dev == root_dev, exe_sha256 matches,
   MAP_SHARED refused with EOPNOTSUPP, RO write refused with EROFS, result == 25).
3. Verify ALL disallowed mmap paths are STILL refused (`EOPNOTSUPP`):
   - Writable cached mount (`rw,mode=cached,validate=strict`): MAP_PRIVATE & MAP_SHARED -> EOPNOTSUPP
   - Uncached RO mount (`ro,mode=uncached,validate=strict`): MAP_PRIVATE -> EOPNOTSUPP
   - Non-strict RO mount (`ro,mode=cached,validate=header`): MAP_PRIVATE -> EOPNOTSUPP
4. Verify image bytes remain bit-for-bit identical after execution and validate cleanly under `stable/layout.py`.
"""
from __future__ import annotations

import errno
import json
import mmap
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import require
from merge import digest
from stable import layout
from stable.recorder import StableVolume
from kernel.m11.tools.collector import atomic_save
from kernel.m11.tools.controller import attach_loop, detach_loop, get_mountinfo_line, ioctl_get_snapshot

M12_DIRS = "app:dev:etc/tributary:proc:srv/app:sys"


def build_probe_image(eval_bin_path: Path, out_img: Path) -> dict:
    eval_bytes = eval_bin_path.read_bytes()
    require(len(eval_bytes) <= layout.MAX_PAYLOAD_BYTES,
            f"eval binary {len(eval_bytes)} B exceeds v1 cap {layout.MAX_PAYLOAD_BYTES} B")
    img = layout.init_image()
    vol = StableVolume(img, tracked=False)
    vol.write_file("srv/app/eval", eval_bytes, mode=0o755, uid=0, gid=0)
    vol.write_file("srv/app/manifest.txt", b"module=calc\n", mode=0o644, uid=101, gid=201)
    vol.write_file("srv/app/calc.expr", b"x * f + 1\n", mode=0o644, uid=101, gid=201)
    vol.write_file("etc/tributary/factor.conf", b"input=6\nfactor=4\nlabel=m12_probe\n", mode=0o640, uid=102, gid=202)
    vol.write_file("app/duty_a.txt", b"1\n", mode=0o644, uid=0, gid=0)
    vol.write_file("app/duty_b.txt", b"1\n", mode=0o644, uid=0, gid=0)
    cat = layout.validate_image(img, include_data=True)
    raw = bytes(img)
    out_img.write_bytes(raw)
    return {
        "image_sha256": digest(raw),
        "eval_size": len(eval_bytes),
        "eval_sha256": digest(eval_bytes),
        "slots": {k: v.slot for k, v in sorted(cat.files.items())},
    }


def _expect_mmap_refused(path: Path, flags: int, prot: int, label: str) -> dict:
    with open(path, "rb") as f:
        sz = max(1, min(4096, os.fstat(f.fileno()).st_size))
        try:
            m = mmap.mmap(f.fileno(), sz, flags=flags, prot=prot)
            m.close()
            raise AssertionError(f"{label}: mmap unexpectedly succeeded!")
        except OSError as e:
            require(e.errno == errno.EOPNOTSUPP, f"{label}: expected EOPNOTSUPP, got errno={e.errno} ({e})")
            return {"refused": True, "errno": e.errno, "err": os.strerror(e.errno)}


def run_step2(eval_bin: Path, out_dir: Path, out_img: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = build_probe_image(eval_bin, out_img)
    before_sha = meta["image_sha256"]

    with tempfile.TemporaryDirectory(prefix="m12-step2-") as td:
        td_p = Path(td)
        mp = td_p / "mnt"
        mp.mkdir()
        ldev = attach_loop(out_img)
        try:
            # 1. Verified immutable RO cached mount -> execute /mnt/srv/app/eval directly!
            opts_ro = f"ro,mode=cached,validate=strict,dirs={M12_DIRS},epoch_id=m12_step2_ro"
            subprocess.run(["mount", "-t", "tributary_stable", "-o", opts_ro, ldev, str(mp)], check=True)
            try:
                mi_ro = get_mountinfo_line(mp)
                require(mi_ro is not None and " - tributary_stable " in mi_ro and "build_id=m12-ro-mmap-v1" in mi_ro,
                        f"unexpected mountinfo: {mi_ro!r}")
                proc = subprocess.run([str(mp / "srv/app/eval"), str(mp)], capture_output=True, text=True, check=True)
                out_txt = proc.stdout
                bs = out_txt.index("M12_BOOT_RECORD_BEGIN\n") + len("M12_BOOT_RECORD_BEGIN\n")
                be = out_txt.index("\nM12_BOOT_RECORD_END")
                rec = json.loads(out_txt[bs:be])
                require(rec["root_fs_magic"] == "0x54524942" and rec["root_fs_magic_is_trib"] is True, "bad fs magic")
                require(rec["exe_sha256"] == meta["eval_sha256"], "exe_sha256 mismatch")
                require(rec["exe_dev"] == rec["root_dev"] == rec["srv_app_dev"] == rec["etc_tributary_dev"],
                        f"device mismatch: {rec['exe_dev']} vs {rec['root_dev']}")
                require(rec["ro_enforced"] is True and rec["shared_mmap_refused"] is True, "RO/shared_mmap check failed")
                require(rec["app_ok"] is True and rec["app_result"]["result"] == 25, f"bad app result: {rec}")
                snap = ioctl_get_snapshot(mp)
                eval_slot_blk = 16 + 16 * meta["slots"]["srv/app/eval"]
                require(eval_slot_blk in snap["reads"], "execve mmap did not record eval slot read!")
            finally:
                subprocess.run(["umount", str(mp)], check=True)

            # 2. Writable cached mount -> BOTH MAP_PRIVATE and MAP_SHARED MUST refuse with EOPNOTSUPP!
            opts_rw = f"rw,mode=cached,validate=strict,dirs={M12_DIRS},epoch_id=m12_step2_rw"
            subprocess.run(["mount", "-t", "tributary_stable", "-o", opts_rw, ldev, str(mp)], check=True)
            try:
                rw_priv = _expect_mmap_refused(mp / "srv/app/eval", mmap.MAP_PRIVATE, mmap.PROT_READ, "rw_private")
                rw_sh = _expect_mmap_refused(mp / "srv/app/manifest.txt", mmap.MAP_SHARED, mmap.PROT_READ, "rw_shared")
                exec_rw_refused = False
                try:
                    subprocess.run([str(mp / "srv/app/eval"), str(mp)], capture_output=True, check=True)
                except OSError as e:
                    # Kernel returns EOPNOTSUPP / ETXTBSY / ENOEXEC or SIGKILL when elf_map fails
                    exec_rw_refused = True
                except subprocess.CalledProcessError as e:
                    exec_rw_refused = (e.returncode != 0)
                require(exec_rw_refused, "execve unexpectedly succeeded on writable branch mount!")
            finally:
                subprocess.run(["umount", str(mp)], check=True)

            # 3. Uncached RO mount -> MAP_PRIVATE MUST refuse with EOPNOTSUPP!
            opts_unc = f"ro,mode=uncached,validate=strict,dirs={M12_DIRS},epoch_id=m12_step2_unc"
            subprocess.run(["mount", "-t", "tributary_stable", "-o", opts_unc, ldev, str(mp)], check=True)
            try:
                ro_unc = _expect_mmap_refused(mp / "srv/app/eval", mmap.MAP_PRIVATE, mmap.PROT_READ, "ro_uncached")
            finally:
                subprocess.run(["umount", str(mp)], check=True)

            # 4. Non-strict RO mount -> MAP_PRIVATE MUST refuse with EOPNOTSUPP!
            opts_hdr = f"ro,mode=cached,validate=header,dirs={M12_DIRS},epoch_id=m12_step2_hdr"
            subprocess.run(["mount", "-t", "tributary_stable", "-o", opts_hdr, ldev, str(mp)], check=True)
            try:
                ro_hdr = _expect_mmap_refused(mp / "srv/app/eval", mmap.MAP_PRIVATE, mmap.PROT_READ, "ro_nonstrict")
            finally:
                subprocess.run(["umount", str(mp)], check=True)
        finally:
            detach_loop(ldev)

    after_bytes = out_img.read_bytes()
    after_sha = digest(after_bytes)
    require(after_sha == before_sha, f"image bytes mutated during RO exec/refusal tests! {after_sha} != {before_sha}")
    layout.validate_image(after_bytes)

    result = {
        "step2_passed": True,
        "image_meta": meta,
        "image_unchanged_after_tests": True,
        "ro_mountinfo": mi_ro,
        "ro_exec_record": rec,
        "ro_exec_recorded_eval_slot_read": True,
        "refusals": {
            "rw_cached_map_private": rw_priv,
            "rw_cached_map_shared": rw_sh,
            "rw_cached_exec_refused": exec_rw_refused,
            "ro_uncached_map_private": ro_unc,
            "ro_nonstrict_map_private": ro_hdr,
        },
    }
    atomic_save(out_dir / "step2_ro_exec.json", (json.dumps(result, indent=2) + "\n").encode())
    return result


def main() -> int:
    res = run_step2(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
    print(json.dumps({"step2_passed": res["step2_passed"], "eval_size": res["image_meta"]["eval_size"], "result": res["ro_exec_record"]["app_result"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
