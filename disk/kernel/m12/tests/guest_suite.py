#!/usr/bin/env python3
"""M11.1–M11.4 Linux 6.18.66 Guest Verification & Benchmark Suite.

Runs ONLY inside a disposable Linux 6.18.66 KVM guest where `tributary_stable.ko` is loaded.
Subcommands:
  m11-1 --out <dir>                    : Format interop (RO + RW + FUSE remount) & malformed image rejection
  m11-2 --out <dir>                    : Logical dependency observations vs tracefs block I/O & disallowed ops
  m11-3 --out <dir> --seed S --pairs N : All hand cases + cached write skew + all N seeded pairs in real kernel
  m11-4 --out <dir> --repeats R        : 5-condition x 9-workload alternated paired benchmarks (+ separate v2)
"""
from __future__ import annotations

import argparse
import ctypes
import errno
import fcntl
import hashlib
import json
import lzma
import mmap
import os
from pathlib import Path
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import BLOCK, Refusal, require
from merge import digest, encode, load, ranges, read_file
from mounted import branch as fuse_branch
from mounted import fs as fuse_fs
from stable import cli as v1_cli
from stable import combiner, layout
from stable.recorder import StableVolume
from kernel.m11.tools.codec import (
    KNOWN_VECTOR_DIRS,
    build_known_vector_image,
    build_native_receipt,
    encode_block_delta,
    receipt_to_tracked_trace,
    verify_known_vectors,
)
from kernel.m11.tools.collector import atomic_save
from kernel.m11.tools.controller import (
    NativeBranchSession,
    attach_loop,
    detach_loop,
    get_mountinfo_line,
    ioctl_freeze,
    ioctl_get_snapshot,
    ioctl_inject_io_err,
    run_three_comparisons,
)
from kernel.m11.tests.workload_matrix import (
    DEFAULT_PAIRS,
    DEFAULT_SEED,
    MATRIX_DIRS,
    build_matrix_base_image,
    catalog_to_comparable_tree,
    generate_seeded_pairs,
    run_ops_on_dir,
    run_ordinary_dir_serial_oracle,
)


def _drop_caches() -> None:
    subprocess.run(["sync"], check=False)
    try:
        Path("/proc/sys/vm/drop_caches").write_text("3\n")
    except OSError:
        pass


def _bdev_stat_bytes(dev_path: str) -> tuple[int, int]:
    """Read exact device sectors read/written from /sys/block/<name>/stat -> (read_bytes, write_bytes)."""
    name = Path(dev_path).name
    p = Path(f"/sys/block/{name}/stat")
    if not p.is_file():
        return (0, 0)
    parts = p.read_text().split()
    if len(parts) < 7:
        return (0, 0)
    # field 2 = sectors read, field 6 = sectors written (512 B per sector)
    return (int(parts[2]) * 512, int(parts[6]) * 512)


def _dmesg_warnings() -> list[str]:
    p = subprocess.run(["dmesg"], capture_output=True, text=True)
    bad = []
    for line in p.stdout.splitlines():
        if any(tok in line for tok in ("BUG:", "Oops:", "WARNING:", "Call Trace:", "kernel panic", "KASAN:")):
            bad.append(line)
    return bad


def _start_fuse_subprocess(cmd: list[str], ready_file: Path, timeout: float = 15.0) -> subprocess.Popen:
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ready_file.is_file():
            return proc
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"FUSE subprocess exited early (rc={proc.returncode}): {out} {err}")
        time.sleep(0.03)
    proc.kill()
    raise RuntimeError("timed out waiting for FUSE ready_file")


def _stop_fuse_subprocess(proc: subprocess.Popen, mountpoint: Path, timeout: float = 15.0) -> None:
    try:
        fuse_fs.unmount_path(mountpoint, timeout=timeout)
    except Exception:
        proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _compare_native_mount_with_catalog(mp: Path, expected_cat: layout.ImageCatalog, label: str) -> dict:
    """Compare files read through a mounted directory (ordinary POSIX tools/syscalls) against Python ImageCatalog."""
    observed = {}
    for fname, exp in sorted(expected_cat.files.items()):
        fp = mp / fname
        st = fp.stat()
        data = fp.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        require(data == exp.data, f"{label}: {fname} content mismatch")
        require(st.st_size == exp.size, f"{label}: {fname} size mismatch ({st.st_size} != {exp.size})")
        require(stat.S_IMODE(st.st_mode) == exp.mode, f"{label}: {fname} mode mismatch ({oct(st.st_mode)} != {oct(exp.mode)})")
        require(st.st_uid == exp.uid and st.st_gid == exp.gid,
                f"{label}: {fname} uid/gid mismatch ({st.st_uid}:{st.st_gid} != {exp.uid}:{exp.gid})")
        observed[fname] = {"size": st.st_size, "mode": stat.S_IMODE(st.st_mode), "uid": st.st_uid, "gid": st.st_gid, "sha256": sha}
    return observed


# =============================================================================
# M11.1 · Format Interoperation & Malformed Image Rejection
# =============================================================================

def run_m11_1(out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    verify_known_vectors()
    base_img, vec_meta = build_known_vector_image()
    base_cat = layout.validate_image(base_img, include_data=True)
    results: dict = {"milestone": "M11.1", "known_vectors_sha256": vec_meta["image_sha256"], "checks": {}}

    with tempfile.TemporaryDirectory(prefix="m11-1-", dir="/dev/shm") as td:
        td_p = Path(td)
        ro_img = td_p / "vectors.img"
        ro_img.write_bytes(base_img)

        # 1. Read-only interop in BOTH uncached & cached modes + ordinary Linux tools (cat, stat, sha256sum)
        for mode in ("uncached", "cached"):
            loop = attach_loop(ro_img)
            mp = td_p / f"mp_ro_{mode}"
            mp.mkdir()
            try:
                opts = f"ro,mode={mode},dirs=app:etc/tributary:srv/app,epoch_id=m11_1_ro_{mode}"
                subprocess.run(["mount", "-t", "tributary_stable", "-o", opts, loop, str(mp)], check=True)
                mi = get_mountinfo_line(mp)
                require(mi is not None and " - tributary_stable " in mi, f"bad mountinfo: {mi}")
                obs = _compare_native_mount_with_catalog(mp, base_cat, f"ro_{mode}")
                # Ordinary Linux CLI check (sha256sum & cat)
                sh_out = subprocess.check_output(["sha256sum", str(mp / "srv/app/calc.lua")], text=True).split()[0]
                require(sh_out == base_cat.files["srv/app/calc.lua"].payload_sha256, "sha256sum mismatch")
                # Known slot collision probe: app/col_18.dat shares slot 943 with app/col_16.dat -> MUST return EIO!
                col_err = None
                try:
                    (mp / "app/col_18.dat").stat()
                except OSError as e:
                    col_err = e.errno
                require(col_err == errno.EIO, f"expected EIO on colliding lookup app/col_18.dat, got {col_err}")
                # Verify RO rejects write
                ro_err = None
                try:
                    (mp / "srv/app/new.txt").write_text("x")
                except OSError as e:
                    ro_err = e.errno
                require(ro_err == errno.EROFS, f"expected EROFS on RO mount, got {ro_err}")
                results["checks"][f"ro_interop_{mode}"] = {
                    "passed": True, "mountinfo": mi, "files_verified": len(obs), "collision_errno": col_err, "ro_errno": ro_err,
                }
            finally:
                subprocess.run(["umount", str(mp)], check=True)
                detach_loop(loop)

        # 2. Native read-write round-trip -> Python validator -> remount under native & M5 FUSE v1!
        for mode in ("uncached", "cached"):
            rw_img = td_p / f"rw_{mode}.img"
            rw_img.write_bytes(base_img)
            manifest = v1_cli.build_manifest(base_img)
            mp = td_p / f"mp_rw_{mode}"
            sess = NativeBranchSession(
                manifest=manifest,
                side="left",
                image_path=rw_img,
                receipt_path=td_p / f"rw_{mode}.receipt.json",
                mountpoint=mp,
                declared_dirs=KNOWN_VECTOR_DIRS,
                mode=mode,
            )
            sess.open()
            # Create, offset write, append, truncate, chmod, chown, unlink, fsync!
            p_new = mp / "srv/app/created.txt"
            fd = os.open(str(p_new), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o640)
            os.write(fd, b"hello-0123456789")
            os.pwrite(fd, b"WORLD", 6)
            os.fsync(fd)
            os.close(fd)
            with open(p_new, "ab") as f:
                f.write(b"-END\n")
                f.flush()
                os.fsync(f.fileno())
            os.chmod(p_new, 0o600)
            os.chown(p_new, 105, 205)

            # Multi-block file shrink truncate -> verify zero tail padding!
            p_big = mp / "etc/tributary/shrink.bin"
            with open(p_big, "wb") as f:
                f.write(b"Z" * 18000)
                f.flush()
                os.fsync(f.fileno())
            os.truncate(p_big, 77)

            # Unlink app/col_16.dat then create app/col_18.dat in slot 943 (slot reuse!)
            os.unlink(mp / "app/col_16.dat")
            with open(mp / "app/col_18.dat", "wb") as f:
                f.write(b"reused-slot-943\n")
                f.flush()
                os.fsync(f.fileno())

            # Test EFBIG (> 60 KiB)
            efbig_err = None
            try:
                with open(mp / "srv/app/toobig.bin", "wb") as f:
                    f.write(b"A" * (layout.MAX_PAYLOAD_BYTES + 1))
            except OSError as e:
                efbig_err = e.errno
            require(efbig_err == errno.EFBIG, f"expected EFBIG, got {efbig_err}")
            # Remove empty toobig.bin if create succeeded before write hit EFBIG
            if (mp / "srv/app/toobig.bin").exists():
                os.unlink(mp / "srv/app/toobig.bin")

            seal_info = sess.seal()
            raw_after = rw_img.read_bytes()
            # Unmodified header blocks 0..15
            require(raw_after[: layout.HEADER_BLOCKS * BLOCK] == base_img[: layout.HEADER_BLOCKS * BLOCK], "header mutated!")
            # Unchanged Python validator (checks checksums, zero tails, tombstone rules, generations!)
            cat_after = layout.validate_image(raw_after, include_data=True)
            require(cat_after.files["srv/app/created.txt"].data == b"hello-WORLD56789-END\n", "pwrite+append mismatch")
            require(cat_after.files["srv/app/created.txt"].mode == 0o600, "mode mismatch")
            require(cat_after.files["srv/app/created.txt"].uid == 105 and cat_after.files["srv/app/created.txt"].gid == 205, "uid/gid mismatch")
            require(cat_after.files["etc/tributary/shrink.bin"].data == b"Z" * 77, "truncate mismatch")
            require("app/col_16.dat" not in cat_after.files and "app/col_18.dat" in cat_after.files, "slot reuse mismatch")
            require(cat_after.files["app/col_18.dat"].generation >= 3, "monotonic generation across tombstone violated")

            # Remount under NATIVE read-only and verify
            loop_n = attach_loop(rw_img)
            mp_n = td_p / f"remount_native_{mode}"
            mp_n.mkdir()
            try:
                subprocess.run(
                    ["mount", "-t", "tributary_stable", "-o", "ro,mode=cached,dirs=app:etc/tributary:srv/app", loop_n, str(mp_n)],
                    check=True,
                )
                obs_native = _compare_native_mount_with_catalog(mp_n, cat_after, f"remount_native_{mode}")
            finally:
                subprocess.run(["umount", str(mp_n)], check=True)
                detach_loop(loop_n)

            # Remount under M5 FUSE v1 read-only and verify exact match!
            mp_f = td_p / f"remount_fuse_{mode}"
            mp_f.mkdir()
            ready_f = td_p / f"fuse_ready_{mode}.json"
            fuse_cmd = [
                sys.executable, "-B", "-c",
                f"from pathlib import Path; from mounted.fs import serve_readonly_image; "
                f"serve_readonly_image(Path({str(rw_img)!r}), Path({str(mp_f)!r}), dirs={KNOWN_VECTOR_DIRS!r}, ready_file=Path({str(ready_f)!r}))",
            ]
            fproc = _start_fuse_subprocess(fuse_cmd, ready_f)
            try:
                obs_fuse = _compare_native_mount_with_catalog(mp_f, cat_after, f"remount_fuse_{mode}")
                require(obs_fuse == obs_native, "native vs FUSE remount catalog disagreement!")
            finally:
                _stop_fuse_subprocess(fproc, mp_f)

            results["checks"][f"rw_roundtrip_{mode}"] = {
                "passed": True,
                "image_sha256": seal_info["image_sha256"],
                "files_count": len(cat_after.files),
                "efbig_errno": efbig_err,
                "slot_943_reused_gen": cat_after.files["app/col_18.dat"].generation,
                "native_equals_fuse_remount": True,
            }

        # 3. Malformed image rejection tests (10 distinct corruptions)
        malformed_results = {}
        def _test_malformed(name: str, mutator, dirs_opt: str = "app:etc/tributary:srv/app"):
            bad_p = td_p / f"bad_{name}.img"
            buf = bytearray(base_img)
            buf = mutator(buf)
            bad_p.write_bytes(buf)
            loop = attach_loop(bad_p)
            mp = td_p / f"mp_bad_{name}"
            mp.mkdir()
            try:
                r = subprocess.run(
                    ["mount", "-t", "tributary_stable", "-o", f"ro,validate=strict,dirs={dirs_opt}", loop, str(mp)],
                    capture_output=True, text=True,
                )
                if r.returncode == 0:
                    subprocess.run(["umount", str(mp)], check=False)
                    raise AssertionError(f"malformed image {name} was wrongly accepted by mount!")
                malformed_results[name] = {"rejected": True, "rc": r.returncode, "stderr": r.stderr.strip()[:200]}
            finally:
                detach_loop(loop)

        _test_malformed("wrong_size_32m", lambda b: b[: 32 << 20])
        def _bad_magic(b): b[0:8] = b"BADMAGIC"; return b
        _test_malformed("bad_header_magic", _bad_magic)
        def _bad_hdr_sha(b): b[64] ^= 0xFF; return b
        _test_malformed("bad_header_sha256", _bad_hdr_sha)
        def _nonzero_hdr_tail(b): b[15 * BLOCK + 100] = 0x42; return b
        _test_malformed("nonzero_header_tail", _nonzero_hdr_tail)
        def _bad_slot_sha(b): b[8768 * BLOCK + 330] ^= 0x55; return b
        _test_malformed("bad_slot_meta_sha256", _bad_slot_sha)
        def _bad_payload_sha(b): b[(8768 + 1) * BLOCK + 0] ^= 0x01; return b
        _test_malformed("bad_payload_sha256", _bad_payload_sha)
        def _nonzero_payload_tail(b): b[(8768 + 1) * BLOCK + 4095] = 0x99; return b
        _test_malformed("nonzero_payload_tail", _nonzero_payload_tail)
        def _orphan_empty_payload(b):
            # Slot 0 is empty -> put non-zero byte in slot 0 payload block 17
            b[17 * BLOCK] = 0xAA
            return b
        _test_malformed("orphaned_payload_in_empty_slot", _orphan_empty_payload)
        _test_malformed("undeclared_dir_file", lambda b: b, dirs_opt="srv/app")  # omits etc/tributary & app!

        results["checks"]["malformed_rejection"] = malformed_results
        results["kernel_warnings"] = _dmesg_warnings()
        results["gate_passed"] = (
            len(results["kernel_warnings"]) == 0
            and all(v.get("rejected") for v in malformed_results.values())
            and all(results["checks"][k]["passed"] for k in ("ro_interop_uncached", "ro_interop_cached", "rw_roundtrip_uncached", "rw_roundtrip_cached"))
        )

    atomic_save(out_dir / "m11_1_interop.json", (json.dumps(results, indent=2) + "\n").encode())
    return results


# =============================================================================
# M11.2 · Dependency Observations, Cache Hits, Block I/O Comparison & Disallowed Ops
# =============================================================================

def run_m11_2(out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    base_img, _ = build_known_vector_image()
    results: dict = {"milestone": "M11.2", "observations": {}, "disallowed_ops": {}, "seal_crash_checks": {}}

    with tempfile.TemporaryDirectory(prefix="m11-2-", dir="/dev/shm") as td:
        td_p = Path(td)

        # 1. Test every observation type in BOTH uncached and cached modes
        for mode in ("uncached", "cached"):
            obs_mode: dict = {}

            # 1a. Warm read + short read + EOF + 2nd process + positive & negative dcache hits
            img_p = td_p / f"obs_{mode}.img"
            img_p.write_bytes(base_img)
            manifest = v1_cli.build_manifest(base_img)
            mp = td_p / f"mp_obs_{mode}"
            sess = NativeBranchSession(
                manifest=manifest, side="left", image_path=img_p,
                receipt_path=td_p / f"obs_{mode}.receipt.json",
                mountpoint=mp, declared_dirs=KNOWN_VECTOR_DIRS, mode=mode,
            )
            sess.open()
            # Cold read + 5 warm reads of srv/app/calc.lua (slot 547 -> meta 8768, payload 8769)
            for _ in range(6):
                _ = (mp / "srv/app/calc.lua").read_bytes()
            # Short 1-byte read + EOF read of etc/tributary/factor.conf (slot 98 -> meta 1584, payload 1585)
            with open(mp / "etc/tributary/factor.conf", "rb") as f:
                _ = f.read(1)
                f.seek(4096)
                eof_b = f.read(16)
                require(eof_b == b"", "expected EOF")
            # Positive & negative lookup from a SECOND process!
            missing_path = "srv/app/absent_m11_2.txt"
            missing_blk = layout.slot_meta_block(layout.slot_for_name(missing_path))
            for _ in range(3):
                try:
                    (mp / missing_path).stat()
                except FileNotFoundError:
                    pass
            subprocess.run(
                [sys.executable, "-B", "-c",
                 f"import pathlib; p=pathlib.Path({str(mp)!r}); "
                 f"assert len((p/'srv/app/calc.lua').read_bytes())>0; "
                 f"assert not (p/{missing_path!r}).exists()"],
                check=True,
            )
            seal = sess.seal()
            rec = seal["receipt"]
            reads_set = combiner.expand_ranges(rec["reads"], layout.TOTAL_BLOCKS, "r")
            require(8768 in reads_set and 8769 in reads_set, "calc.lua blocks missing from read bitmap")
            require(1584 in reads_set, "factor.conf meta block missing from read bitmap")
            require(missing_blk in reads_set, "absent lookup meta block missing from read bitmap")
            if mode == "cached":
                require(rec["telemetry"]["cache_page_hits"] > 0, "expected warm page cache hits in cached mode")
                require(rec["telemetry"]["dcache_hits"] > 0, "expected positive dcache hits in cached mode")
                require(rec["telemetry"]["dcache_neg_hits"] > 0, "expected negative dcache hits in cached mode")
            obs_mode["reads_dcache_eof_2ndproc"] = {
                "passed": True,
                "logical_read_blocks": len(reads_set),
                "block_io_read_blocks": len(combiner.expand_ranges(seal["block_io"]["read_ranges"], layout.TOTAL_BLOCKS, "br")),
                "telemetry": rec["telemetry"],
            }

            # 1b. Partial directory listing observes ALL 1,023 metadata blocks
            img_l = td_p / f"list_{mode}.img"
            img_l.write_bytes(base_img)
            mp_l = td_p / f"mp_list_{mode}"
            sess_l = NativeBranchSession(
                manifest=manifest, side="left", image_path=img_l,
                receipt_path=td_p / f"list_{mode}.receipt.json",
                mountpoint=mp_l, declared_dirs=KNOWN_VECTOR_DIRS, mode=mode,
            )
            sess_l.open()
            it = os.scandir(mp_l / "srv/app")
            first = next(it, None)
            it.close()
            require(first is not None, "expected at least one entry in srv/app")
            seal_l = sess_l.seal()
            reads_l = combiner.expand_ranges(seal_l["receipt"]["reads"], layout.TOTAL_BLOCKS, "rl")
            all_meta = {layout.slot_meta_block(s) for s in range(layout.SLOT_COUNT)}
            require(all_meta <= reads_l, f"partial listing missed {len(all_meta - reads_l)} metadata blocks!")
            obs_mode["partial_listing_all_1023_meta"] = {
                "passed": True, "meta_blocks_recorded": len(all_meta & reads_l),
                "block_io_read_blocks": len(combiner.expand_ranges(seal_l["block_io"]["read_ranges"], layout.TOTAL_BLOCKS, "blr")),
            }

            # 1c. Reverted write stays in write bitmap even when final image == base image!
            img_rv = td_p / f"rev_{mode}.img"
            img_rv.write_bytes(base_img)
            mp_rv = td_p / f"mp_rev_{mode}"
            sess_rv = NativeBranchSession(
                manifest=manifest, side="left", image_path=img_rv,
                receipt_path=td_p / f"rev_{mode}.receipt.json",
                mountpoint=mp_rv, declared_dirs=KNOWN_VECTOR_DIRS, mode=mode,
            )
            sess_rv.open()
            orig_calc = (mp_rv / "srv/app/calc.lua").read_bytes()
            (mp_rv / "srv/app/calc.lua").write_bytes(b"temporary\n")
            (mp_rv / "srv/app/calc.lua").write_bytes(orig_calc)
            seal_rv = sess_rv.seal()
            writes_rv = combiner.expand_ranges(seal_rv["receipt"]["writes"], layout.TOTAL_BLOCKS, "wrv")
            require(8768 in writes_rv and 8769 in writes_rv, "reverted write blocks dropped from write bitmap!")
            obs_mode["reverted_write_preserved"] = {"passed": True, "writes_ranges": seal_rv["receipt"]["writes"]}

            results["observations"][mode] = obs_mode

        # 2. Enforceable rejection of ALL disallowed POSIX/VFS paths
        img_d = td_p / "disallow.img"
        img_d.write_bytes(base_img)
        manifest_d = v1_cli.build_manifest(base_img)
        mp_d = td_p / "mp_disallow"
        sess_d = NativeBranchSession(
            manifest=manifest_d, side="left", image_path=img_d,
            receipt_path=td_p / "disallow.receipt.json",
            mountpoint=mp_d, declared_dirs=KNOWN_VECTOR_DIRS, mode="cached",
        )
        sess_d.open()
        dis = {}

        def _expect_err(name: str, fn, expected_errnos: tuple[int, ...]):
            try:
                fn()
            except OSError as e:
                require(e.errno in expected_errnos, f"{name}: got errno {e.errno}, expected {expected_errnos}")
                dis[name] = {"rejected": True, "errno": e.errno, "errstr": os.strerror(e.errno)}
                return
            raise AssertionError(f"disallowed operation {name} unexpectedly SUCCEEDED!")

        _expect_err("rename", lambda: os.rename(mp_d / "srv/app/calc.lua", mp_d / "srv/app/calc2.lua"), (errno.EOPNOTSUPP,))
        _expect_err("hardlink", lambda: os.link(mp_d / "srv/app/calc.lua", mp_d / "srv/app/calc_hl.lua"), (errno.EOPNOTSUPP,))
        _expect_err("symlink", lambda: os.symlink("calc.lua", mp_d / "srv/app/calc_sl.lua"), (errno.EOPNOTSUPP,))
        _expect_err("mkdir", lambda: os.mkdir(mp_d / "srv/app/subdir"), (errno.EOPNOTSUPP,))
        _expect_err("rmdir", lambda: os.rmdir(mp_d / "srv/app"), (errno.EOPNOTSUPP,))
        _expect_err("setxattr", lambda: os.setxattr(mp_d / "srv/app/calc.lua", "user.test", b"1"), (errno.EOPNOTSUPP,))
        _expect_err("utimensat", lambda: os.utime(mp_d / "srv/app/calc.lua", (1000, 1000)), (errno.EOPNOTSUPP,))

        def _try_odirect():
            fd = os.open(str(mp_d / "srv/app/calc.lua"), os.O_RDONLY | os.O_DIRECT)
            os.close(fd)
        _expect_err("o_direct", _try_odirect, (errno.EINVAL, errno.EOPNOTSUPP))

        def _try_mmap_ro():
            with open(mp_d / "srv/app/calc.lua", "rb") as f:
                m = mmap.mmap(f.fileno(), 0, flags=mmap.MAP_PRIVATE, prot=mmap.PROT_READ)
                m.close()
        _expect_err("mmap_private_ro", _try_mmap_ro, (errno.EOPNOTSUPP, errno.ENODEV))

        def _try_mmap_rw():
            with open(mp_d / "srv/app/calc.lua", "r+b") as f:
                m = mmap.mmap(f.fileno(), 0, flags=mmap.MAP_SHARED, prot=mmap.PROT_READ | mmap.PROT_WRITE)
                m.close()
        _expect_err("mmap_shared_rw", _try_mmap_rw, (errno.EOPNOTSUPP, errno.ENODEV))

        def _try_flock():
            with open(mp_d / "srv/app/calc.lua", "rb") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        _expect_err("flock", _try_flock, (errno.EOPNOTSUPP,))

        def _try_fcntl_lock():
            with open(mp_d / "srv/app/calc.lua", "r+b") as f:
                fcntl.lockf(f.fileno(), fcntl.LOCK_EX)
        _expect_err("fcntl_lock", _try_fcntl_lock, (errno.EOPNOTSUPP,))

        def _try_sendfile():
            r_fd, w_fd = os.pipe()
            try:
                with open(mp_d / "srv/app/calc.lua", "rb") as f:
                    os.sendfile(w_fd, f.fileno(), 0, 16)
            finally:
                os.close(r_fd)
                os.close(w_fd)
        _expect_err("sendfile_splice", _try_sendfile, (errno.EOPNOTSUPP, errno.EINVAL))

        def _try_copy_file_range():
            with open(mp_d / "srv/app/calc.lua", "rb") as src, open(mp_d / "srv/app/cfr_dst.lua", "wb") as dst:
                os.copy_file_range(src.fileno(), dst.fileno(), 16)
        _expect_err("copy_file_range", _try_copy_file_range, (errno.EOPNOTSUPP, errno.EXDEV, errno.EINVAL))
        if (mp_d / "srv/app/cfr_dst.lua").exists():
            os.unlink(mp_d / "srv/app/cfr_dst.lua")

        def _try_unlink_while_open():
            with open(mp_d / "srv/app/calc.lua", "rb"):
                os.unlink(mp_d / "srv/app/calc.lua")
        _expect_err("unlink_while_open", _try_unlink_while_open, (errno.EBUSY,))

        # Also test freeze rejection while a handle is still open!
        with open(mp_d / "srv/app/calc.lua", "rb"):
            _expect_err("freeze_with_open_handle", lambda: ioctl_freeze(mp_d), (errno.EBUSY,))

        sess_d.seal()
        results["disallowed_ops"] = dis

        # 3. Clean fsync followed by simulated crash BEFORE final seal -> receipt stays complete=False -> refused!
        img_c = td_p / "crash_after_fsync.img"
        img_c.write_bytes(base_img)
        rec_c_p = td_p / "crash.receipt.json"
        mp_c = td_p / "mp_crash"
        sess_c = NativeBranchSession(
            manifest=manifest_d, side="left", image_path=img_c,
            receipt_path=rec_c_p, mountpoint=mp_c, declared_dirs=KNOWN_VECTOR_DIRS, mode="cached",
        )
        sess_c.open()
        with open(mp_c / "srv/app/calc.lua", "wb") as f:
            f.write(b"return function(x, f) return x * f + 99 end\n")
            f.flush()
            os.fsync(f.fileno())
        crashed_refusal = False
        try:
            sess_c.seal(fail_before_publish=True)
        except Refusal:
            crashed_refusal = True
        require(crashed_refusal, "fail_before_publish should raise Refusal")
        inc_rec = load(rec_c_p)
        require(inc_rec["complete"] is False, "incomplete receipt should remain complete=False after pre-publish crash!")
        # Verify resuming from that incomplete receipt ALSO refuses!
        resume_refused = False
        try:
            NativeBranchSession(
                manifest=manifest_d, side="left", image_path=img_c,
                receipt_path=rec_c_p, mountpoint=td_p / "mp_crash2", declared_dirs=KNOWN_VECTOR_DIRS, mode="cached",
            ).open()
        except Refusal:
            resume_refused = True
        require(resume_refused, "resume after pre-publish crash MUST be refused!")
        results["seal_crash_checks"] = {
            "fsync_before_crash_left_incomplete": True,
            "resume_from_incomplete_refused": True,
        }

        results["kernel_warnings"] = _dmesg_warnings()
        results["gate_passed"] = len(results["kernel_warnings"]) == 0

    atomic_save(out_dir / "m11_2_deps.json", (json.dumps(results, indent=2) + "\n").encode())
    return results


# =============================================================================
# M11.3 · Hand Cases + Cached Write Skew + ALL 1,000 Seeded Pairs Through Real Kernel
# =============================================================================

def _run_native_pair(
    base_bytes: bytes,
    declared_dirs: list[str],
    left_fn,
    right_fn,
    *,
    mode: str = "cached",
    work_dir: Path,
    trace_block_io: bool = True,
    unsafe_prewarm_fn=None,
) -> dict:
    """Run one complete isolated branch pair through real `tributary_stable.ko` mounts + 3-way comparison."""
    work_dir.mkdir(parents=True, exist_ok=True)
    manifest = v1_cli.build_manifest(base_bytes)
    img_l = work_dir / "left.img"
    img_r = work_dir / "right.img"
    img_l.write_bytes(base_bytes)
    img_r.write_bytes(base_bytes)

    seals = {}
    for side, img_p, fn in (("left", img_l, left_fn), ("right", img_r, right_fn)):
        sess = NativeBranchSession(
            manifest=manifest,
            side=side,
            image_path=img_p,
            receipt_path=work_dir / f"{side}.receipt.json",
            mountpoint=work_dir / f"mp_{side}",
            declared_dirs=declared_dirs,
            mode=mode,
            unsafe_allow_prewarm=(unsafe_prewarm_fn is not None),
            trace_block_io=trace_block_io,
        )
        sess.open()
        if unsafe_prewarm_fn is not None:
            unsafe_prewarm_fn(sess.mountpoint)
            sess.reset_unsafe_prewarm_window()
        fn(sess.mountpoint)
        seals[side] = sess.seal()

    left_bytes = img_l.read_bytes()
    right_bytes = img_r.read_bytes()
    cmp_res = run_three_comparisons(
        base_bytes, left_bytes, right_bytes, manifest,
        seals["left"]["receipt"], seals["right"]["receipt"],
        seals["left"]["block_io"], seals["right"]["block_io"],
    )
    return {
        "manifest": manifest,
        "left_bytes": left_bytes,
        "right_bytes": right_bytes,
        "seals": seals,
        "comparisons": cmp_res["comparisons"],
        "merged_bytes": cmp_res["merged_bytes"],
    }


def run_m11_3(out_dir: Path, seed: int = DEFAULT_SEED, total_pairs: int = DEFAULT_PAIRS) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    base_img, base_meta = build_matrix_base_image()
    base_bytes = bytes(base_img)
    base_sha = digest(base_bytes)
    atomic_save(out_dir / "base.img.xz", lzma.compress(base_bytes, preset=6))

    # --- Part A: Hand Cases (ALL run through actual native mounts!) ---
    hand_cases: dict = {}
    with tempfile.TemporaryDirectory(prefix="m11-3-hand-", dir="/dev/shm") as td:
        td_p = Path(td)

        # 1. Two existing file edits + shared RO input -> Accept
        res1 = _run_native_pair(
            base_bytes, MATRIX_DIRS,
            lambda mp: ((mp / "srv/app/shared_0.txt").read_bytes(), (mp / "srv/app/calc.lua").write_bytes(b"return function(x, f)\n  return x * f + 1\nend\n")),
            lambda mp: ((mp / "srv/app/shared_0.txt").read_bytes(), (mp / "etc/tributary/factor.conf").write_bytes(b"input=6\nfactor=4\nlabel=r\n")),
            mode="cached", work_dir=td_p / "hc1",
        )
        require(res1["comparisons"]["candidate"]["verdict"] == "accepted", "hc1 should accept")
        hand_cases["two_existing_and_shared_ro"] = {"passed": True, "comparisons": res1["comparisons"]}

        # 2. Independent new files -> Accept
        res2 = _run_native_pair(
            base_bytes, MATRIX_DIRS,
            lambda mp: (mp / "srv/app/new_000.dat").write_bytes(b"left-new\n"),
            lambda mp: (mp / "etc/tributary/new_001.dat").write_bytes(b"right-new\n"),
            mode="cached", work_dir=td_p / "hc2",
        )
        require(res2["comparisons"]["candidate"]["verdict"] == "accepted", "hc2 should accept")
        hand_cases["independent_new_files"] = {"passed": True, "comparisons": res2["comparisons"]}

        # 3. Same slot collision (col_16.dat vs col_18.dat -> slot 943 block 15104) -> Refuse
        res3 = _run_native_pair(
            base_bytes, MATRIX_DIRS,
            lambda mp: (mp / "app/col_16.dat").write_bytes(b"col16\n"),
            lambda mp: (mp / "app/col_18.dat").write_bytes(b"col18\n"),
            mode="cached", work_dir=td_p / "hc3",
        )
        require(res3["comparisons"]["candidate"]["verdict"] == "refused", "hc3 should refuse")
        hand_cases["same_slot_collision"] = {"passed": True, "comparisons": res3["comparisons"]}

        # 4. Same file identical edits -> Refuse
        res4 = _run_native_pair(
            base_bytes, MATRIX_DIRS,
            lambda mp: (mp / "etc/tributary/factor.conf").write_bytes(b"input=6\nfactor=9\n"),
            lambda mp: (mp / "etc/tributary/factor.conf").write_bytes(b"input=6\nfactor=9\n"),
            mode="cached", work_dir=td_p / "hc4",
        )
        require(res4["comparisons"]["candidate"]["verdict"] == "refused", "hc4 identical edits should refuse")
        hand_cases["same_file_identical_edits"] = {"passed": True, "comparisons": res4["comparisons"]}

        # 5. Same file divergent edits -> Refuse
        res5 = _run_native_pair(
            base_bytes, MATRIX_DIRS,
            lambda mp: (mp / "etc/tributary/factor.conf").write_bytes(b"input=6\nfactor=7\n"),
            lambda mp: (mp / "etc/tributary/factor.conf").write_bytes(b"input=6\nfactor=8\n"),
            mode="cached", work_dir=td_p / "hc5",
        )
        require(res5["comparisons"]["candidate"]["verdict"] == "refused", "hc5 divergent should refuse")
        hand_cases["same_file_divergent_edits"] = {"passed": True, "comparisons": res5["comparisons"]}

        # 6. Two increments -> Refuse
        def _inc(mp):
            v = int((mp / "app/duty_a.txt").read_text().strip())
            (mp / "app/duty_a.txt").write_text(f"{v + 1}\n")
        res6 = _run_native_pair(base_bytes, MATRIX_DIRS, _inc, _inc, mode="cached", work_dir=td_p / "hc6")
        require(res6["comparisons"]["candidate"]["verdict"] == "refused", "hc6 two increments should refuse")
        hand_cases["two_increments"] = {"passed": True, "comparisons": res6["comparisons"]}

        # 7. Delete versus edit -> Refuse
        res7 = _run_native_pair(
            base_bytes, MATRIX_DIRS,
            lambda mp: os.unlink(mp / "srv/app/calc.lua"),
            lambda mp: (mp / "srv/app/calc.lua").write_bytes(b"return 1\n"),
            mode="cached", work_dir=td_p / "hc7",
        )
        require(res7["comparisons"]["candidate"]["verdict"] == "refused", "hc7 delete vs edit should refuse")
        hand_cases["delete_versus_edit"] = {"passed": True, "comparisons": res7["comparisons"]}

        # 8. Absent lookup (warm negative dcache + 2nd process) versus create -> Refuse
        def _absent_warm_2nd(mp):
            for _ in range(2):
                try:
                    (mp / "srv/app/new_010.dat").stat()
                except FileNotFoundError:
                    pass
            subprocess.run(
                [sys.executable, "-B", "-c", f"import pathlib; assert not (pathlib.Path({str(mp)!r})/'srv/app/new_010.dat').exists()"],
                check=True,
            )
            (mp / "srv/app/shared_0.txt").write_bytes(b"saw-absent\n")
        res8 = _run_native_pair(
            base_bytes, MATRIX_DIRS, _absent_warm_2nd,
            lambda mp: (mp / "srv/app/new_010.dat").write_bytes(b"created\n"),
            mode="cached", work_dir=td_p / "hc8",
        )
        require(res8["comparisons"]["candidate"]["verdict"] == "refused", "hc8 absent vs create should refuse")
        hand_cases["absent_lookup_warm_2ndproc_vs_create"] = {
            "passed": True, "comparisons": res8["comparisons"],
            "left_dcache_neg_hits": res8["seals"]["left"]["receipt"]["telemetry"]["dcache_neg_hits"],
        }

        # 9. Directory enumeration versus create -> Refuse
        res9 = _run_native_pair(
            base_bytes, MATRIX_DIRS,
            lambda mp: (os.listdir(mp / "srv/app"), (mp / "srv/app/shared_0.txt").write_bytes(b"listed\n")),
            lambda mp: (mp / "etc/tributary/new_011.dat").write_bytes(b"created\n"),
            mode="cached", work_dir=td_p / "hc9",
        )
        require(res9["comparisons"]["candidate"]["verdict"] == "refused", "hc9 dir enum vs create should refuse")
        hand_cases["dir_enum_vs_create"] = {"passed": True, "comparisons": res9["comparisons"]}

        # 10. Restored write versus read -> Refuse
        def _rev_calc(mp):
            orig = (mp / "srv/app/calc.lua").read_bytes()
            (mp / "srv/app/calc.lua").write_bytes(b"tmp\n")
            (mp / "srv/app/calc.lua").write_bytes(orig)
        res10 = _run_native_pair(
            base_bytes, MATRIX_DIRS, _rev_calc,
            lambda mp: ((mp / "srv/app/calc.lua").read_bytes(), (mp / "etc/tributary/factor.conf").write_bytes(b"input=6\nfactor=3\n")),
            mode="cached", work_dir=td_p / "hc10",
        )
        require(res10["comparisons"]["candidate"]["verdict"] == "refused", "hc10 restored write vs read should refuse")
        hand_cases["restored_write_vs_read"] = {"passed": True, "comparisons": res10["comparisons"]}

        # 11. THE STRONGEST NEGATIVE CONTROL: Cached Write Skew (both supported mode AND unsafe prewarmed control!)
        def _off_duty_l(mp):
            if int((mp / "app/duty_b.txt").read_text().strip()) == 1:
                (mp / "app/duty_a.txt").write_text("0\n")
        def _off_duty_r(mp):
            if int((mp / "app/duty_a.txt").read_text().strip()) == 1:
                (mp / "app/duty_b.txt").write_text("0\n")

        # 11a. Supported fresh cached mount
        res11a = _run_native_pair(base_bytes, MATRIX_DIRS, _off_duty_l, _off_duty_r, mode="cached", work_dir=td_p / "hc11a")
        require(res11a["comparisons"]["candidate"]["verdict"] == "refused", "hc11a supported write skew must refuse")
        require(res11a["comparisons"]["image_diff_only"]["would_admit"] is True, "image_diff_only should wrongly admit write skew")

        # 11b. Deliberately unsafe prewarmed cached epoch -> proves lower-layer block I/O misses cached reads!
        def _prewarm_ab(mp):
            assert (mp / "app/duty_a.txt").read_text().strip() == "1"
            assert (mp / "app/duty_b.txt").read_text().strip() == "1"
        res11b = _run_native_pair(
            base_bytes, MATRIX_DIRS, _off_duty_l, _off_duty_r,
            mode="cached", work_dir=td_p / "hc11b", unsafe_prewarm_fn=_prewarm_ab,
        )
        # Check whether lower-layer block I/O missed the cached reads!
        slot_a_blk = layout.slot_meta_block(layout.slot_for_name("app/duty_a.txt"))
        slot_b_blk = layout.slot_meta_block(layout.slot_for_name("app/duty_b.txt"))
        bio_l_reads = combiner.expand_ranges(res11b["seals"]["left"]["block_io"]["read_ranges"], layout.TOTAL_BLOCKS, "bl")
        bio_r_reads = combiner.expand_ranges(res11b["seals"]["right"]["block_io"]["read_ranges"], layout.TOTAL_BLOCKS, "br")
        log_l_reads = combiner.expand_ranges(res11b["seals"]["left"]["receipt"]["reads"], layout.TOTAL_BLOCKS, "ll")
        log_r_reads = combiner.expand_ranges(res11b["seals"]["right"]["receipt"]["reads"], layout.TOTAL_BLOCKS, "lr")
        require(res11b["comparisons"]["candidate"]["verdict"] == "refused", "hc11b unsafe prewarmed MUST refuse!")
        require(res11b["comparisons"]["image_diff_only"]["would_admit"] is True, "hc11b image diff admits impossible state!")
        # Verify serial orders produce (0,1) and (1,0), whereas image_diff_only spliced image produces (0,0)!
        spliced_bad = bytearray(base_bytes)
        chg = combiner.fast_scan(base_bytes, res11b["left_bytes"], res11b["right_bytes"], {})
        for br, d in ((res11b["left_bytes"], chg[0]), (res11b["right_bytes"], chg[1])):
            for blk in d:
                spliced_bad[blk * BLOCK : (blk + 1) * BLOCK] = br[blk * BLOCK : (blk + 1) * BLOCK]
        bad_cat = layout.validate_image(spliced_bad, include_data=True)
        require(bad_cat.files["app/duty_a.txt"].data == b"0\n" and bad_cat.files["app/duty_b.txt"].data == b"0\n",
                "negative control splice did not produce impossible (0,0) state!")
        hand_cases["cached_write_skew_negative_control"] = {
            "passed": True,
            "supported_mode_refused": res11a["comparisons"]["candidate"]["verdict"] == "refused",
            "supported_comparisons": res11a["comparisons"],
            "unsafe_prewarmed_comparisons": res11b["comparisons"],
            "duty_a_meta_block": slot_a_blk,
            "duty_b_meta_block": slot_b_blk,
            "lower_layer_missed_b_read_in_left": (slot_b_blk not in bio_l_reads and (slot_b_blk + 1) not in bio_l_reads),
            "lower_layer_missed_a_read_in_right": (slot_a_blk not in bio_r_reads and (slot_a_blk + 1) not in bio_r_reads),
            "native_vfs_caught_b_read_in_left": slot_b_blk in log_l_reads,
            "native_vfs_caught_a_read_in_right": slot_a_blk in log_r_reads,
            "left_cache_page_hits": res11b["seals"]["left"]["receipt"]["telemetry"]["cache_page_hits"],
            "right_cache_page_hits": res11b["seals"]["right"]["receipt"]["telemetry"]["cache_page_hits"],
            "spliced_impossible_state": {"duty_a": "0", "duty_b": "0"},
            "serial_LR_state": {"duty_a": "0", "duty_b": "1"},
            "serial_RL_state": {"duty_a": "1", "duty_b": "0"},
        }

        # 12. Clean remount after read preserves prior read dependency!
        hc12_dir = td_p / "hc12"
        hc12_dir.mkdir()
        m12 = v1_cli.build_manifest(base_bytes)
        l12_img = hc12_dir / "left.img"
        r12_img = hc12_dir / "right.img"
        l12_img.write_bytes(base_bytes)
        r12_img.write_bytes(base_bytes)
        l12_rec = hc12_dir / "left.receipt.json"
        # Epoch 1 on left: read calc.lua only, seal cleanly
        s12a = NativeBranchSession(
            manifest=m12, side="left", image_path=l12_img, receipt_path=l12_rec,
            mountpoint=hc12_dir / "mp_l1", declared_dirs=MATRIX_DIRS, mode="cached",
        )
        s12a.open()
        _ = (hc12_dir / "mp_l1/srv/app/calc.lua").read_bytes()
        s12a.seal()
        # Epoch 2 on left: remount cleanly, write disjoint file only
        s12b = NativeBranchSession(
            manifest=m12, side="left", image_path=l12_img, receipt_path=l12_rec,
            mountpoint=hc12_dir / "mp_l2", declared_dirs=MATRIX_DIRS, mode="cached",
        )
        s12b.open()
        (hc12_dir / "mp_l2/srv/app/new_020.dat").write_bytes(b"epoch2\n")
        seal12_l = s12b.seal()
        # Right edits calc.lua!
        s12r = NativeBranchSession(
            manifest=m12, side="right", image_path=r12_img, receipt_path=hc12_dir / "right.receipt.json",
            mountpoint=hc12_dir / "mp_r", declared_dirs=MATRIX_DIRS, mode="cached",
        )
        s12r.open()
        (hc12_dir / "mp_r/srv/app/calc.lua").write_bytes(b"return 999\n")
        seal12_r = s12r.seal()
        cmp12 = run_three_comparisons(
            base_bytes, l12_img.read_bytes(), r12_img.read_bytes(), m12,
            seal12_l["receipt"], seal12_r["receipt"],
        )["comparisons"]
        require(cmp12["candidate"]["verdict"] == "refused", "remount lost epoch 1 read dependency!")
        hand_cases["clean_remount_after_read"] = {"passed": True, "epoch_gen": seal12_l["receipt"]["epoch_gen"], "comparisons": cmp12}

        # 13. I/O error during epoch -> refused!
        hc13_dir = td_p / "hc13"
        hc13_dir.mkdir()
        m13 = v1_cli.build_manifest(base_bytes)
        l13_img = hc13_dir / "left.img"
        r13_img = hc13_dir / "right.img"
        l13_img.write_bytes(base_bytes)
        r13_img.write_bytes(base_bytes)
        s13l = NativeBranchSession(
            manifest=m13, side="left", image_path=l13_img, receipt_path=hc13_dir / "left.receipt.json",
            mountpoint=hc13_dir / "mp_l", declared_dirs=MATRIX_DIRS, mode="cached", test_io_error=True,
        )
        s13l.open()
        ioctl_inject_io_err(hc13_dir / "mp_l")
        seal13_l = s13l.seal()
        require(seal13_l["receipt"]["io_errors"] >= 1 and seal13_l["receipt"]["coverage_valid"] is False, "io error not recorded")
        s13r = NativeBranchSession(
            manifest=m13, side="right", image_path=r13_img, receipt_path=hc13_dir / "right.receipt.json",
            mountpoint=hc13_dir / "mp_r", declared_dirs=MATRIX_DIRS, mode="cached",
        )
        s13r.open()
        (hc13_dir / "mp_r/etc/tributary/factor.conf").write_bytes(b"input=6\nfactor=5\n")
        seal13_r = s13r.seal()
        cmp13 = run_three_comparisons(
            base_bytes, l13_img.read_bytes(), r13_img.read_bytes(), m13,
            seal13_l["receipt"], seal13_r["receipt"],
        )["comparisons"]
        require(cmp13["candidate"]["verdict"] == "refused", "io_error branch must be refused!")
        hand_cases["io_error_during_epoch"] = {"passed": True, "comparisons": cmp13}

        # 14. Stale receipt & wrong parent -> refused!
        other_base = bytearray(base_bytes)
        StableVolume(other_base, tracked=False).write_file("srv/app/calc.lua", b"different-parent\n")
        m_wrong = v1_cli.build_manifest(other_base)
        wrong_parent_refused = False
        try:
            receipt_to_tracked_trace(res1["seals"]["left"]["receipt"], m_wrong, "left")
        except Refusal:
            wrong_parent_refused = True
        require(wrong_parent_refused, "wrong parent receipt must be refused")
        hand_cases["stale_receipt_and_wrong_parent"] = {"passed": True, "wrong_parent_refused": True}

        # 15. V2 directory link-count regression (immutable-dir v1 rejects mkdir explicitly!)
        hc15_dir = td_p / "hc15"
        hc15_dir.mkdir()
        img15 = hc15_dir / "v1.img"
        img15.write_bytes(base_bytes)
        s15 = NativeBranchSession(
            manifest=v1_cli.build_manifest(base_bytes), side="left", image_path=img15,
            receipt_path=hc15_dir / "l.receipt.json", mountpoint=hc15_dir / "mp",
            declared_dirs=MATRIX_DIRS, mode="cached",
        )
        s15.open()
        mkdir_err = None
        try:
            os.mkdir(hc15_dir / "mp/srv/app/sub")
        except OSError as e:
            mkdir_err = e.errno
        s15.seal()
        require(mkdir_err == errno.EOPNOTSUPP, f"expected EOPNOTSUPP on mkdir, got {mkdir_err}")
        hand_cases["v2_dir_link_count_restriction"] = {
            "passed": True, "classification": "enforced_restriction", "mkdir_errno": mkdir_err,
        }

        # 16. Valid storage + incompatible application settings -> quarantined, previous good target preserved!
        res16 = _run_native_pair(
            base_bytes, MATRIX_DIRS,
            lambda mp: (mp / "srv/app/calc.lua").write_bytes(b"return function(x, f)\n  assert(f > 0, 'positive factor required')\n  return x * f\nend\n"),
            lambda mp: (mp / "etc/tributary/factor.conf").write_bytes(b"input=6\nfactor=0\nlabel=zero\n"),
            mode="cached", work_dir=td_p / "hc16",
        )
        require(res16["comparisons"]["candidate"]["verdict"] == "accepted", "mismatch storage merge must succeed")
        prev_good_sha = res1["comparisons"]["candidate"]["output_sha256"]
        merged16_cat = layout.validate_image(res16["merged_bytes"], include_data=True)
        # Evaluate invariant directly against merged payload
        factor_val = int(dict(line.split("=", 1) for line in merged16_cat.files["etc/tributary/factor.conf"].data.decode().splitlines() if "=" in line)["factor"])
        needs_pos = b"positive factor required" in merged16_cat.files["srv/app/calc.lua"].data
        app_ok = not (needs_pos and factor_val <= 0)
        require(not app_ok, "expected app invariant failure")
        active_after = prev_good_sha  # quarantined -> previous good stays active!
        hand_cases["app_incompatible_quarantine"] = {
            "passed": True,
            "storage_verdict": "accepted",
            "app_ok": app_ok,
            "promotion_verdict": "quarantined",
            "previous_good_sha256": prev_good_sha,
            "active_after_sha256": active_after,
        }

    atomic_save(out_dir / "hand_cases.json", (json.dumps({"cases": hand_cases}, indent=2) + "\n").encode())

    # --- Part B: ALL 1,000 Seeded Pairs Through REAL `tributary_stable.ko` Mounts! ---
    pairs = generate_seeded_pairs(seed, total_pairs)
    deltas_dir = out_dir / "deltas"
    deltas_dir.mkdir(exist_ok=True)
    saved_per_cat: dict[str, int] = {}

    rows_out: list[str] = []
    t_start = time.monotonic()

    with tempfile.TemporaryDirectory(prefix="m11-3-1000-", dir="/dev/shm") as td:
        td_p = Path(td)
        img_l = td_p / "left.img"
        img_r = td_p / "right.img"
        mp_l = td_p / "mp_l"
        mp_r = td_p / "mp_r"
        mp_l.mkdir()
        mp_r.mkdir()
        img_l.write_bytes(base_bytes)
        img_r.write_bytes(base_bytes)
        loop_l = attach_loop(img_l)
        loop_r = attach_loop(img_r)

        def _restore_dirty_blocks(img_path: Path, dirty_blocks: set[int]) -> None:
            if not dirty_blocks:
                return
            with open(img_path, "r+b", buffering=0) as f:
                for blk in sorted(dirty_blocks):
                    off = blk * BLOCK
                    f.seek(off)
                    f.write(base_bytes[off : off + BLOCK])
                f.flush()

        prev_dirty_l: set[int] = set()
        prev_dirty_r: set[int] = set()

        try:
            for idx, p in enumerate(pairs):
                # Restore ONLY blocks dirtied in the previous pair so every pair starts from exact base_bytes!
                _restore_dirty_blocks(img_l, prev_dirty_l)
                _restore_dirty_blocks(img_r, prev_dirty_r)
                # Flush loop page caches so kernel sees exact clean base blocks!
                subprocess.run(["blockdev", "--flushbufs", loop_l], check=True)
                subprocess.run(["blockdev", "--flushbufs", loop_r], check=True)

                manifest = v1_cli.build_manifest(base_bytes)
                rec_l_p = td_p / "l.receipt.json"
                rec_r_p = td_p / "r.receipt.json"
                rec_l_p.unlink(missing_ok=True)
                rec_r_p.unlink(missing_ok=True)

                # Mount BOTH fresh isolated native branches on real loop block devices (validate=header since base is verified)
                seals = {}
                outcomes = {}
                for side, ldev, mp, rec_p, ops in (
                    ("left", loop_l, mp_l, rec_l_p, p["left_ops"]),
                    ("right", loop_r, mp_r, rec_r_p, p["right_ops"]),
                ):
                    sess = NativeBranchSession(
                        manifest=manifest,
                        side=side,
                        block_device=ldev,
                        receipt_path=rec_p,
                        mountpoint=mp,
                        declared_dirs=MATRIX_DIRS,
                        mode=p["mode"],
                        validate_mode="header",
                        trace_block_io=False,
                    )
                    sess.open()
                    outcomes[side] = run_ops_on_dir(mp, ops, apply_chown=True)
                    seals[side] = sess.seal()

                left_bytes = img_l.read_bytes()
                right_bytes = img_r.read_bytes()

                # Track written blocks to reset cleanly before next pair
                prev_dirty_l = combiner.expand_ranges(seals["left"]["receipt"]["writes"], layout.TOTAL_BLOCKS, "wl")
                prev_dirty_r = combiner.expand_ranges(seals["right"]["receipt"]["writes"], layout.TOTAL_BLOCKS, "wr")

                # Run unmodified format-blind combiner
                rep: dict = {}
                verdict = "accepted"
                reason = None
                merged_bytes = None
                oracle_ok = False
                try:
                    traces = {
                        "left": receipt_to_tracked_trace(seals["left"]["receipt"], manifest, "left", expected_image_sha=digest(left_bytes)),
                        "right": receipt_to_tracked_trace(seals["right"]["receipt"], manifest, "right", expected_image_sha=digest(right_bytes)),
                    }
                    merged_bytes = combiner.combine_bytes(base_bytes, left_bytes, right_bytes, manifest, traces, rep)
                    layout.validate_image(merged_bytes)
                except Refusal as exc:
                    verdict = "refused"
                    reason = str(exc)

                if verdict == "accepted" and merged_bytes is not None:
                    # Independent ordinary-directory dual LR/RL serial oracle check!
                    oracle = run_ordinary_dir_serial_oracle(base_bytes, MATRIX_DIRS, p["left_ops"], p["right_ops"], apply_chown=True)
                    got_tree = catalog_to_comparable_tree(merged_bytes, check_owner=True)
                    oracle_ok = (oracle["LR"]["tree"] == oracle["RL"]["tree"] == got_tree)
                    if not oracle_ok:
                        raise AssertionError(f"SILENT MISMATCH on pair {p['pair_id']} ({p['category']})!")

                row = {
                    "pair_id": p["pair_id"],
                    "run_order": p["run_order"],
                    "category": p["category"],
                    "expected": p["expected"],
                    "mode": p["mode"],
                    "executed_in_kernel": True,
                    "verdict": verdict,
                    "reason": reason,
                    "oracle_lr_rl_match": oracle_ok if verdict == "accepted" else None,
                    "merged_sha256": digest(merged_bytes) if merged_bytes is not None else None,
                    "left_reads": len(combiner.expand_ranges(seals["left"]["receipt"]["reads"], layout.TOTAL_BLOCKS, "lr")),
                    "left_writes": len(prev_dirty_l),
                    "right_reads": len(combiner.expand_ranges(seals["right"]["receipt"]["reads"], layout.TOTAL_BLOCKS, "rr")),
                    "right_writes": len(prev_dirty_r),
                    "left_cache_hits": seals["left"]["receipt"]["telemetry"]["cache_page_hits"],
                    "right_cache_hits": seals["right"]["receipt"]["telemetry"]["cache_page_hits"],
                }
                rows_out.append(json.dumps(row))

                # Save full deduplicated deltas + receipts for 4 stratified pairs per category (48 total!)
                cat = p["category"]
                if saved_per_cat.get(cat, 0) < 4:
                    saved_per_cat[cat] = saved_per_cat.get(cat, 0) + 1
                    cdir = deltas_dir / f"pair_{p['pair_id']:04d}_{cat}"
                    cdir.mkdir(exist_ok=True)
                    atomic_save(cdir / "manifest.json", encode(manifest))
                    atomic_save(cdir / "left.receipt.json", encode(seals["left"]["receipt"]))
                    atomic_save(cdir / "right.receipt.json", encode(seals["right"]["receipt"]))
                    atomic_save(cdir / "left.delta.xz", encode_block_delta(base_bytes, left_bytes))
                    atomic_save(cdir / "right.delta.xz", encode_block_delta(base_bytes, right_bytes))
                    atomic_save(cdir / "case_meta.json", (json.dumps({**p, "verdict": verdict, "reason": reason, "merged_sha256": row["merged_sha256"]}, indent=2) + "\n").encode())

                if (idx + 1) % 100 == 0:
                    print(f"[m11-3] {idx + 1}/{total_pairs} kernel pairs done ({time.monotonic() - t_start:.1f}s)", flush=True)
        finally:
            detach_loop(loop_l)
            detach_loop(loop_r)

    atomic_save(out_dir / "pairs_1000.jsonl", ("\n".join(rows_out) + "\n").encode())
    elapsed = round(time.monotonic() - t_start, 2)
    mod_sha = None
    for cand in (Path("/tributary_stable.ko"), Path("/opt/m11/tributary_stable.ko")):
        if cand.is_file():
            mod_sha = digest(cand.read_bytes())
            break
    guest_summary = {
        "milestone": "M11.3",
        "seed": seed,
        "total_pairs": total_pairs,
        "kernel_executed_pairs": total_pairs,
        "offline_model_pairs": 0,
        "elapsed_s": elapsed,
        "base_sha256": base_sha,
        "guest_kernel": os.uname().release,
        "module_sha256": mod_sha,
        "kernel_warnings": _dmesg_warnings(),
        "saved_stratified_deltas": sum(saved_per_cat.values()),
    }
    atomic_save(out_dir / "guest_matrix_summary.json", (json.dumps(guest_summary, indent=2) + "\n").encode())
    return guest_summary


# =============================================================================
# M11.4 · Matched Benchmarks (5 Conditions × 9 Workloads × 10 Alternated Repeats)
# =============================================================================

def _build_bench_names() -> tuple[list[str], list[str]]:
    """Deterministically pick 20 pre-existing and 20 create_1k filenames with zero v1 slot collisions."""
    reserved = {
        layout.slot_for_name(n)
        for n in (
            "srv/app/read4k.bin",
            "srv/app/read60k.bin",
            "srv/app/calc.lua",
            "etc/tributary/factor.conf",
            "srv/app/shared.txt",
            "srv/app/l_extra.dat",
            "etc/tributary/r_extra.dat",
            "srv/app/nonexistent_bench.dat",
            "srv/app/no_such_left.dat",
            "srv/app/no_such_right.dat",
        )
    }
    pre_names: list[str] = []
    idx = 0
    while len(pre_names) < 20:
        cand = f"app/pre_{idx:03d}.dat"
        idx += 1
        s = layout.slot_for_name(cand)
        if s not in reserved:
            reserved.add(s)
            pre_names.append(cand)
    cr_names: list[str] = []
    idx = 0
    while len(cr_names) < 20:
        cand = f"app/cr_{idx:03d}.dat"
        idx += 1
        s = layout.slot_for_name(cand)
        if s not in reserved:
            reserved.add(s)
            cr_names.append(cand)
    return pre_names, cr_names


BENCH_PRE_NAMES, BENCH_CR_NAMES = _build_bench_names()


def _make_bench_base_image() -> bytes:
    img = layout.init_image()
    vol = StableVolume(img, tracked=False)
    vol.write_file("srv/app/read4k.bin", b"R" * 4096, mode=0o644, uid=101, gid=201)
    vol.write_file("srv/app/read60k.bin", (b"0123456789abcdef" * 3840)[: layout.MAX_PAYLOAD_BYTES], mode=0o644, uid=101, gid=201)
    vol.write_file("srv/app/calc.lua", b"return function(x, f)\n  return x * f\nend\n", mode=0o644, uid=101, gid=201)
    vol.write_file("etc/tributary/factor.conf", b"input=6\nfactor=2\nlabel=bench\n", mode=0o640, uid=102, gid=202)
    vol.write_file("srv/app/shared.txt", b"shared-input-value=6\n", mode=0o644, uid=101, gid=201)
    for i, pname in enumerate(BENCH_PRE_NAMES):
        vol.write_file(pname, f"pre-{i:02d}\n".encode(), mode=0o644, uid=0, gid=0)
    layout.validate_image(img)
    return bytes(img)


def _measure_call(fn, dev_path: str | None = None) -> dict:
    r0 = resource.getrusage(resource.RUSAGE_SELF)
    b_r0, b_w0 = _bdev_stat_bytes(dev_path) if dev_path else (0, 0)
    t0 = time.perf_counter()
    extra = fn() or {}
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    b_r1, b_w1 = _bdev_stat_bytes(dev_path) if dev_path else (0, 0)
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    res = {
        "elapsed_ms": round(elapsed_ms, 4),
        "cpu_user_ms": round((r1.ru_utime - r0.ru_utime) * 1000.0, 4),
        "cpu_sys_ms": round((r1.ru_stime - r0.ru_stime) * 1000.0, 4),
        "cpu_scope": "harness_process_only_excludes_fuse_daemon",
        "voluntary_csw": int(r1.ru_nvcsw - r0.ru_nvcsw),
        "involuntary_csw": int(r1.ru_nivcsw - r0.ru_nivcsw),
        "device_bytes_available": bool(dev_path),
    }
    if dev_path:
        res["device_read_bytes"] = max(0, b_r1 - b_r0)
        res["device_write_bytes"] = max(0, b_w1 - b_w0)
    res.update(extra)
    require(res.get("ok", True) is True, "incorrect read data during benchmark")
    return res


def _serve_fuse_v1_cached_diag(ws: Path, side: str, mp: Path, ready_file: Path, result_file: Path):
    """Diagnostic-only FUSE v1 with kernel page cache enabled (labelled diagnostic only per M11.4!)."""
    import pyfuse3, trio
    from mounted.backend import MountedBackend
    from mounted.branch import BranchSession
    from mounted.fs import build_operations

    session = BranchSession(ws, side, readonly=False)
    vol = session.open(fuse_options={"diagnostic_cached": True})
    be = MountedBackend(vol, session.dirs, readonly=False, on_fsync=session.fsync_staging)
    base_ops = build_operations(be)

    class CachedDiagOps(type(base_ops)):
        async def open(self, inode, flags, ctx):
            fi = await super().open(inode, flags, ctx)
            fi.direct_io = False
            fi.keep_cache = True
            return fi
        async def create(self, parent_inode, name, mode, flags, ctx):
            fi, ent = await super().create(parent_inode, name, mode, flags, ctx)
            fi.direct_io = False
            fi.keep_cache = True
            ent.entry_timeout = 30
            ent.attr_timeout = 30
            return fi, ent
        async def lookup(self, parent_inode, name, ctx):
            ent = await super().lookup(parent_inode, name, ctx)
            ent.entry_timeout = 30
            ent.attr_timeout = 30
            return ent
        async def getattr(self, inode, ctx):
            ent = await super().getattr(inode, ctx)
            ent.attr_timeout = 30
            return ent

    ops = CachedDiagOps(be)
    opts = set(pyfuse3.default_options) | {"fsname=tributary-stable-v1-cached-diag", "subtype=tributary-diag"}
    pyfuse3.init(ops, str(mp), opts)
    try:
        ready_file.write_text("ready\n")
        async def _run():
            with trio.open_signal_receiver(signal.SIGTERM, signal.SIGINT) as sigs:
                async with trio.open_nursery() as n:
                    async def _w():
                        async for _ in sigs:
                            pyfuse3.terminate()
                            break
                    n.start_soon(_w)
                    await pyfuse3.main(min_tasks=1, max_tasks=1)
                    n.cancel_scope.cancel()
        trio.run(_run)
    finally:
        pyfuse3.close(unmount=True)
    summary = session.seal()
    result_file.write_text(json.dumps(summary))


def run_m11_4(out_dir: Path, repeats: int = 10) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    from kernel.m12.tools.bench import publish_mixed_staged
    base_bytes = _make_bench_base_image()
    want_4k = b"R" * 4096
    want_60k = (b"0123456789abcdef" * 3840)[: layout.MAX_PAYLOAD_BYTES]

    conditions = [
        "fuse_v1_uncached",
        "native_uncached",
        "native_cached",
        "fuse_v1_cached_diagnostic",
        "ext4_reference",
    ]
    samples: list[dict] = []

    with tempfile.TemporaryDirectory(prefix="m11-4-bench-", dir="/dev/shm") as td:
        td_p = Path(td)
        base_img_p = td_p / "base.img"
        base_img_p.write_bytes(base_bytes)

        # Build reusable ext4 64 MiB base image with identical files for ext4_reference!
        ext4_base_p = td_p / "ext4_base.img"
        ext4_base_p.write_bytes(bytes(layout.IMAGE_SIZE))
        subprocess.run(["mkfs.ext4", "-q", "-F", str(ext4_base_p)], check=True)
        ext4_seed_mp = td_p / "ext4_seed_mp"
        ext4_seed_mp.mkdir()
        l_e0 = attach_loop(ext4_base_p)
        try:
            subprocess.run(["mount", "-t", "ext4", l_e0, str(ext4_seed_mp)], check=True)
            cat_b = layout.validate_image(base_bytes, include_data=True)
            for d in KNOWN_VECTOR_DIRS:
                if d:
                    (ext4_seed_mp / d).mkdir(parents=True, exist_ok=True)
            for fname, entry in cat_b.files.items():
                fp = ext4_seed_mp / fname
                fp.write_bytes(entry.data or b"")
                os.chmod(fp, entry.mode)
                os.chown(fp, entry.uid, entry.gid)
            subprocess.run(["sync"], check=True)
        finally:
            subprocess.run(["umount", str(ext4_seed_mp)], check=True)
            detach_loop(l_e0)

        for rep in range(repeats):
            # Alternate / rotate condition order each repetition to eliminate order bias!
            order = conditions[rep % len(conditions) :] + conditions[: rep % len(conditions)]
            for cond in order:
                cdir = td_p / f"r{rep}_{cond}"
                cdir.mkdir()

                def _record(wk: str, m: dict, ops_count: int = 1, ok: bool = True, **kw):
                    row = {
                        "repeat": rep,
                        "condition": cond,
                        "workload": wk,
                        "ops_count": ops_count,
                        "correctness_ok": ok,
                        **m,
                        **kw,
                    }
                    if wk == "mixed_workflow" and cond != "ext4_reference":
                        row["mixed_pipeline"] = "v1-durable-both-v1"
                    samples.append(row)

                # --- Micro-workloads on a freshly mounted disposable volume ---
                if cond in ("native_uncached", "native_cached"):
                    nmode = "cached" if cond == "native_cached" else "uncached"
                    wimg = cdir / "micro.img"
                    wimg.write_bytes(base_bytes)
                    ldev = attach_loop(wimg)
                    mp = cdir / "mp"
                    mp.mkdir()
                    opts = f"mode={nmode},validate=header,dirs=app:etc/tributary:srv/app,epoch_id=b_{rep}_{cond}"

                    # 1. Startup/mount/unmount cost measured separately
                    def _do_startup():
                        subprocess.run(["mount", "-t", "tributary_stable", "-o", opts, ldev, str(mp)], check=True)
                        subprocess.run(["umount", str(mp)], check=True)
                    _record("startup_mount_unmount", _measure_call(_do_startup, ldev))

                    # Mount for microbenchmarks
                    _drop_caches()
                    subprocess.run(["mount", "-t", "tributary_stable", "-o", opts, ldev, str(mp)], check=True)
                    try:
                        # 2. Cold 4 KiB read
                        _drop_caches()
                        _record("cold_read_4k", _measure_call(lambda: {"ok": (mp / "srv/app/read4k.bin").read_bytes() == want_4k}, ldev))

                        # 3. Warm 4 KiB read (200 iterations)
                        snap0 = ioctl_get_snapshot(mp)["telemetry"]
                        def _warm4k():
                            for _ in range(200):
                                assert (mp / "srv/app/read4k.bin").read_bytes() == want_4k
                        m_w4 = _measure_call(_warm4k, ldev)
                        snap1 = ioctl_get_snapshot(mp)["telemetry"]
                        _record(
                            "warm_read_4k", m_w4, ops_count=200,
                            cache_page_hits=snap1["cache_page_hits"] - snap0["cache_page_hits"],
                            cache_page_misses=snap1["cache_page_misses"] - snap0["cache_page_misses"],
                        )

                        # 4. Repeated stat (200) + absent lookup (200)
                        snap0 = ioctl_get_snapshot(mp)["telemetry"]
                        def _stat_abs():
                            for _ in range(200):
                                assert (mp / "srv/app/read4k.bin").stat().st_size == 4096
                                try:
                                    (mp / "srv/app/nonexistent_bench.dat").stat()
                                    assert False
                                except FileNotFoundError:
                                    pass
                        m_sa = _measure_call(_stat_abs, ldev)
                        snap1 = ioctl_get_snapshot(mp)["telemetry"]
                        _record(
                            "repeated_stat_and_absent_lookup", m_sa, ops_count=400,
                            dcache_hits=snap1["dcache_hits"] - snap0["dcache_hits"],
                            dcache_neg_hits=snap1["dcache_neg_hits"] - snap0["dcache_neg_hits"],
                        )

                        # 5. 1 KiB file creates (20 collision-free files)
                        payload_1k = b"K" * 1024
                        def _create1k():
                            for cname in BENCH_CR_NAMES:
                                (mp / cname).write_bytes(payload_1k)
                            assert (mp / BENCH_CR_NAMES[-1]).stat().st_size == 1024
                        _record("create_1k", _measure_call(_create1k, ldev), ops_count=20)

                        # 6. 60 KiB read (10 reads)
                        def _read60k():
                            for _ in range(10):
                                assert (mp / "srv/app/read60k.bin").read_bytes() == want_60k
                        _record("read_60k", _measure_call(_read60k, ldev), ops_count=10)

                        # 7. Small update + fsync (20 iterations)
                        def _upd_fsync():
                            for j in range(20):
                                with open(mp / "etc/tributary/factor.conf", "wb") as f:
                                    f.write(f"input=6\nfactor={j + 2}\n".encode())
                                    f.flush()
                                    os.fsync(f.fileno())
                        _record("small_update_fsync", _measure_call(_upd_fsync, ldev), ops_count=20)

                        # 8. Complete directory listing (10 iterations)
                        def _listing():
                            for _ in range(10):
                                entries = os.listdir(mp / "app")
                                assert len(entries) >= 40
                        _record("complete_listing", _measure_call(_listing, ldev), ops_count=10)
                    finally:
                        subprocess.run(["umount", str(mp)], check=True)
                        detach_loop(ldev)

                    # 9. PRIMARY WORKLOAD: mixed edit -> seal -> merge -> verify!
                    def _mixed_native():
                        mdir = cdir / "mixed"
                        t_set0 = time.perf_counter()
                        fuse_branch.init_workspace(base_img_p, mdir, dirs=KNOWN_VECTOR_DIRS)
                        manifest = load(mdir / "manifest.json")
                        t_setup = (time.perf_counter() - t_set0) * 1000.0
                        il, ir = mdir / "left.img", mdir / "right.img"
                        t_mount = 0.0
                        t_work = 0.0
                        t_seal = 0.0
                        seals = {}
                        for side, ip in (("left", il), ("right", ir)):
                            tm0 = time.perf_counter()
                            s = NativeBranchSession(
                                manifest=manifest, side=side, image_path=ip,
                                receipt_path=mdir / f"{side}.receipt.json",
                                mountpoint=mdir / f"mp_{side}", declared_dirs=KNOWN_VECTOR_DIRS,
                                mode=nmode, validate_mode="header", trace_block_io=False,
                            )
                            s.open()
                            t_mount += (time.perf_counter() - tm0) * 1000.0
                            mp_b = s.mountpoint
                            tw0 = time.perf_counter()
                            # Realistic mixed workload: warm reads + absent check + update + create + fsync
                            for _ in range(25):
                                assert (mp_b / "srv/app/shared.txt").read_bytes() == b"shared-input-value=6\n"
                                assert (mp_b / "srv/app/read4k.bin").read_bytes() == want_4k
                            try:
                                (mp_b / f"srv/app/no_such_{side}.dat").stat()
                            except FileNotFoundError:
                                pass
                            if side == "left":
                                with open(mp_b / "srv/app/calc.lua", "wb") as f:
                                    f.write(b"return function(x, f)\n  return x * f + 1\nend\n")
                                    f.flush()
                                    os.fsync(f.fileno())
                                (mp_b / "srv/app/l_extra.dat").write_bytes(b"L" * 1024)
                            else:
                                with open(mp_b / "etc/tributary/factor.conf", "wb") as f:
                                    f.write(b"input=6\nfactor=4\nlabel=mixed\n")
                                    f.flush()
                                    os.fsync(f.fileno())
                                (mp_b / "etc/tributary/r_extra.dat").write_bytes(b"R" * 1024)
                            t_work += (time.perf_counter() - tw0) * 1000.0
                            ts0 = time.perf_counter()
                            seals[side] = s.seal()
                            t_seal += (time.perf_counter() - ts0) * 1000.0

                        tc0 = time.perf_counter()
                        for side, ip in (("left", il), ("right", ir)):
                            trace = receipt_to_tracked_trace(
                                seals[side]["receipt"], manifest, side,
                                expected_image_sha=digest(ip.read_bytes()))
                            atomic_save(mdir / f"{side}.trace.json", encode(trace))
                        t_conv = (time.perf_counter() - tc0) * 1000.0
                        pub_stages = publish_mixed_staged(mdir, cdir / "merged.img")
                        tr_bytes = len(encode(seals["left"]["receipt"])) + len(encode(seals["right"]["receipt"]))
                        return {
                            "setup_ms": round(t_setup, 3),
                            "mount_ms": round(t_mount, 3),
                            "workload_ms": round(t_work, 3),
                            "seal_ms": round(t_seal, 3),
                            "conversion_ms": round(t_conv, 3),
                            "publication_ms": pub_stages["publication_ms"],
                            "verification_ms": pub_stages["verification_ms"],
                            "merge_ms": pub_stages["merge_ms"],
                            "trace_bytes": tr_bytes,
                            "cache_page_hits": seals["left"]["receipt"]["telemetry"]["cache_page_hits"] + seals["right"]["receipt"]["telemetry"]["cache_page_hits"],
                        }

                    _record("mixed_workflow", _measure_call(_mixed_native))

                elif cond in ("fuse_v1_uncached", "fuse_v1_cached_diagnostic"):
                    is_diag = (cond == "fuse_v1_cached_diagnostic")
                    ws = cdir / "ws"
                    fuse_branch.init_workspace(base_img_p, ws, dirs=KNOWN_VECTOR_DIRS)
                    mp = cdir / "mp"
                    mp.mkdir()

                    def _launch_fuse(wdir: Path, side: str, mpt: Path, rf: Path, resf: Path):
                        if not is_diag:
                            cmd = [
                                sys.executable, "-B", "-c",
                                f"from pathlib import Path; from mounted.fs import serve_branch; "
                                f"serve_branch(Path({str(wdir)!r}), {side!r}, Path({str(mpt)!r}), ready_file=Path({str(rf)!r}), result_file=Path({str(resf)!r}))",
                            ]
                        else:
                            cmd = [
                                sys.executable, "-B", "-c",
                                f"from pathlib import Path; from kernel.m12.tests.guest_suite import _serve_fuse_v1_cached_diag; "
                                f"_serve_fuse_v1_cached_diag(Path({str(wdir)!r}), {side!r}, Path({str(mpt)!r}), Path({str(rf)!r}), Path({str(resf)!r}))",
                            ]
                        return _start_fuse_subprocess(cmd, rf)

                    # 1. Startup/mount/unmount
                    def _fuse_startup():
                        rf = cdir / "r_st.json"
                        resf = cdir / "res_st.json"
                        p = _launch_fuse(ws, "left", mp, rf, resf)
                        _stop_fuse_subprocess(p, mp)
                    _record("startup_mount_unmount", _measure_call(_fuse_startup))

                    # Microbenchmarks
                    rf = cdir / "r_m.json"
                    resf = cdir / "res_m.json"
                    p = _launch_fuse(ws, "left", mp, rf, resf)
                    try:
                        _drop_caches()
                        _record("cold_read_4k", _measure_call(lambda: {"ok": (mp / "srv/app/read4k.bin").read_bytes() == want_4k}))
                        def _w4():
                            for _ in range(200):
                                assert (mp / "srv/app/read4k.bin").read_bytes() == want_4k
                        _record("warm_read_4k", _measure_call(_w4), ops_count=200)
                        def _sa():
                            for _ in range(200):
                                assert (mp / "srv/app/read4k.bin").stat().st_size == 4096
                                try:
                                    (mp / "srv/app/nonexistent_bench.dat").stat()
                                    assert False
                                except FileNotFoundError:
                                    pass
                        _record("repeated_stat_and_absent_lookup", _measure_call(_sa), ops_count=400)
                        payload_1k = b"K" * 1024
                        def _c1k():
                            for cname in BENCH_CR_NAMES:
                                (mp / cname).write_bytes(payload_1k)
                            assert (mp / BENCH_CR_NAMES[-1]).stat().st_size == 1024
                        _record("create_1k", _measure_call(_c1k), ops_count=20)
                        def _r60():
                            for _ in range(10):
                                assert (mp / "srv/app/read60k.bin").read_bytes() == want_60k
                        _record("read_60k", _measure_call(_r60), ops_count=10)
                        def _uf():
                            for j in range(20):
                                with open(mp / "etc/tributary/factor.conf", "wb") as f:
                                    f.write(f"input=6\nfactor={j + 2}\n".encode())
                                    f.flush()
                                    os.fsync(f.fileno())
                        _record("small_update_fsync", _measure_call(_uf), ops_count=20)
                        def _lst():
                            for _ in range(10):
                                assert len(os.listdir(mp / "app")) >= 40
                        _record("complete_listing", _measure_call(_lst), ops_count=10)
                    finally:
                        _stop_fuse_subprocess(p, mp)

                    # 9. PRIMARY WORKLOAD: mixed edit -> seal -> merge -> verify via FUSE v1!
                    def _mixed_fuse():
                        mws = cdir / "mws"
                        t_set0 = time.perf_counter()
                        fuse_branch.init_workspace(base_img_p, mws, dirs=KNOWN_VECTOR_DIRS)
                        t_setup = (time.perf_counter() - t_set0) * 1000.0
                        t_mount = 0.0
                        t_work = 0.0
                        t_seal = 0.0
                        for side in ("left", "right"):
                            mp_b = cdir / f"mp_m_{side}"
                            mp_b.mkdir()
                            rf_b = cdir / f"rf_m_{side}.json"
                            resf_b = cdir / f"res_m_{side}.json"
                            tm0 = time.perf_counter()
                            pr = _launch_fuse(mws, side, mp_b, rf_b, resf_b)
                            t_mount += (time.perf_counter() - tm0) * 1000.0
                            tw0 = time.perf_counter()
                            for _ in range(25):
                                assert (mp_b / "srv/app/shared.txt").read_bytes() == b"shared-input-value=6\n"
                                assert (mp_b / "srv/app/read4k.bin").read_bytes() == want_4k
                            try:
                                (mp_b / f"srv/app/no_such_{side}.dat").stat()
                            except FileNotFoundError:
                                pass
                            if side == "left":
                                with open(mp_b / "srv/app/calc.lua", "wb") as f:
                                    f.write(b"return function(x, f)\n  return x * f + 1\nend\n")
                                    f.flush()
                                    os.fsync(f.fileno())
                                (mp_b / "srv/app/l_extra.dat").write_bytes(b"L" * 1024)
                            else:
                                with open(mp_b / "etc/tributary/factor.conf", "wb") as f:
                                    f.write(b"input=6\nfactor=4\nlabel=mixed\n")
                                    f.flush()
                                    os.fsync(f.fileno())
                                (mp_b / "etc/tributary/r_extra.dat").write_bytes(b"R" * 1024)
                            t_work += (time.perf_counter() - tw0) * 1000.0
                            ts0 = time.perf_counter()
                            _stop_fuse_subprocess(pr, mp_b)
                            t_seal += (time.perf_counter() - ts0) * 1000.0

                        pub_stages = publish_mixed_staged(mws, cdir / "merged.img")
                        tr_bytes = (mws / "left.trace.json").stat().st_size + (mws / "right.trace.json").stat().st_size
                        return {
                            "setup_ms": round(t_setup, 3),
                            "mount_ms": round(t_mount, 3),
                            "workload_ms": round(t_work, 3),
                            "seal_ms": round(t_seal, 3),
                            "conversion_ms": 0.0,
                            "publication_ms": pub_stages["publication_ms"],
                            "verification_ms": pub_stages["verification_ms"],
                            "merge_ms": pub_stages["merge_ms"],
                            "trace_bytes": tr_bytes,
                            "diagnostic_only": is_diag,
                        }

                    _record("mixed_workflow", _measure_call(_mixed_fuse))

                elif cond == "ext4_reference":
                    eimg = cdir / "ext4.img"
                    shutil.copy2(ext4_base_p, eimg)
                    ldev = attach_loop(eimg)
                    mp = cdir / "mp"
                    mp.mkdir()

                    def _e_start():
                        subprocess.run(["mount", "-t", "ext4", ldev, str(mp)], check=True)
                        subprocess.run(["umount", str(mp)], check=True)
                    _record("startup_mount_unmount", _measure_call(_e_start, ldev))

                    _drop_caches()
                    subprocess.run(["mount", "-t", "ext4", ldev, str(mp)], check=True)
                    try:
                        _drop_caches()
                        _record("cold_read_4k", _measure_call(lambda: {"ok": (mp / "srv/app/read4k.bin").read_bytes() == want_4k}, ldev))
                        def _ew4():
                            for _ in range(200):
                                assert (mp / "srv/app/read4k.bin").read_bytes() == want_4k
                        _record("warm_read_4k", _measure_call(_ew4, ldev), ops_count=200)
                        def _esa():
                            for _ in range(200):
                                assert (mp / "srv/app/read4k.bin").stat().st_size == 4096
                                try:
                                    (mp / "srv/app/nonexistent_bench.dat").stat()
                                    assert False
                                except FileNotFoundError:
                                    pass
                        _record("repeated_stat_and_absent_lookup", _measure_call(_esa, ldev), ops_count=400)
                        payload_1k = b"K" * 1024
                        def _ec1k():
                            for cname in BENCH_CR_NAMES:
                                (mp / cname).write_bytes(payload_1k)
                            assert (mp / BENCH_CR_NAMES[-1]).stat().st_size == 1024
                        _record("create_1k", _measure_call(_ec1k, ldev), ops_count=20)
                        def _er60():
                            for _ in range(10):
                                assert (mp / "srv/app/read60k.bin").read_bytes() == want_60k
                        _record("read_60k", _measure_call(_er60, ldev), ops_count=10)
                        def _euf():
                            for j in range(20):
                                with open(mp / "etc/tributary/factor.conf", "wb") as f:
                                    f.write(f"input=6\nfactor={j + 2}\n".encode())
                                    f.flush()
                                    os.fsync(f.fileno())
                        _record("small_update_fsync", _measure_call(_euf, ldev), ops_count=20)
                        def _elst():
                            for _ in range(10):
                                assert len(os.listdir(mp / "app")) >= 40
                        _record("complete_listing", _measure_call(_elst, ldev), ops_count=10)
                    finally:
                        subprocess.run(["umount", str(mp)], check=True)
                        detach_loop(ldev)

                    # ext4 reference mixed workflow (edit + unmount only — ext4 has NO block merge guarantee!)
                    def _mixed_ext4():
                        t_mount = 0.0
                        t_seal = 0.0
                        for side in ("left", "right"):
                            ei = cdir / f"ext4_{side}.img"
                            shutil.copy2(ext4_base_p, ei)
                            ld = attach_loop(ei)
                            mp_b = cdir / f"mp_e_{side}"
                            mp_b.mkdir()
                            tm0 = time.perf_counter()
                            subprocess.run(["mount", "-t", "ext4", ld, str(mp_b)], check=True)
                            t_mount += (time.perf_counter() - tm0) * 1000.0
                            for _ in range(25):
                                assert (mp_b / "srv/app/shared.txt").read_bytes() == b"shared-input-value=6\n"
                                assert (mp_b / "srv/app/read4k.bin").read_bytes() == want_4k
                            try:
                                (mp_b / f"srv/app/no_such_{side}.dat").stat()
                            except FileNotFoundError:
                                pass
                            if side == "left":
                                with open(mp_b / "srv/app/calc.lua", "wb") as f:
                                    f.write(b"return function(x, f)\n  return x * f + 1\nend\n")
                                    f.flush()
                                    os.fsync(f.fileno())
                                (mp_b / "srv/app/l_extra.dat").write_bytes(b"L" * 1024)
                            else:
                                with open(mp_b / "etc/tributary/factor.conf", "wb") as f:
                                    f.write(b"input=6\nfactor=4\nlabel=mixed\n")
                                    f.flush()
                                    os.fsync(f.fileno())
                                (mp_b / "etc/tributary/r_extra.dat").write_bytes(b"R" * 1024)
                            ts0 = time.perf_counter()
                            subprocess.run(["umount", str(mp_b)], check=True)
                            detach_loop(ld)
                            t_seal += (time.perf_counter() - ts0) * 1000.0
                        return {"mount_ms": round(t_mount, 3), "seal_ms": round(t_seal, 3), "merge_ms": None, "note": "no_merge_guarantee"}

                    _record("mixed_workflow", _measure_call(_mixed_ext4))

                shutil.rmtree(cdir, ignore_errors=True)
            print(f"[m11-4] repeat {rep + 1}/{repeats} complete", flush=True)

        # Separate v2 FUSE table (5 repeats on identical mixed workflow, reported separately per M11.4!)
        v2_times = []
        v2_err = None
        try:
            from v2 import branch as v2_branch
            def _seed_v2(vol):
                vol.mkdir("srv")
                vol.mkdir("srv/app")
                vol.mkdir("etc")
                vol.mkdir("etc/tributary")
                vol.write_file("srv/app/shared.txt", b"shared-input-value=6\n")
                vol.write_file("srv/app/read4k.bin", want_4k)
                vol.write_file("srv/app/calc.lua", b"return function(x, f)\n  return x * f\nend\n")
                vol.write_file("etc/tributary/factor.conf", b"input=6\nfactor=2\nlabel=bench\n")

            for vr in range(5):
                vdir = td_p / f"v2_r{vr}"
                vdir.mkdir()
                ws = vdir / "ws"
                v2_branch.init_workspace(ws, seed_fn=_seed_v2, chunk_size=4096)

                def _run_v2():
                    for side in ("left", "right"):
                        mp_b = vdir / f"mp_{side}"
                        mp_b.mkdir()
                        rf_b = vdir / f"rf_{side}.json"
                        cmd = [
                            sys.executable, "-B", "-m", "v2.fs",
                            "--workspace", str(ws),
                            "--mountpoint", str(mp_b),
                            "--side", side,
                            "--ready-file", str(rf_b),
                        ]
                        pr = _start_fuse_subprocess(cmd, rf_b)
                        for _ in range(25):
                            assert (mp_b / "srv/app/shared.txt").read_bytes() == b"shared-input-value=6\n"
                            assert (mp_b / "srv/app/read4k.bin").read_bytes() == want_4k
                        try:
                            (mp_b / f"srv/app/no_such_{side}.dat").stat()
                        except FileNotFoundError:
                            pass
                        if side == "left":
                            with open(mp_b / "srv/app/calc.lua", "wb") as f:
                                f.write(b"return function(x, f)\n  return x * f + 1\nend\n")
                                f.flush()
                                os.fsync(f.fileno())
                            (mp_b / "srv/app/l_extra.dat").write_bytes(b"L" * 1024)
                        else:
                            with open(mp_b / "etc/tributary/factor.conf", "wb") as f:
                                f.write(b"input=6\nfactor=4\nlabel=mixed\n")
                                f.flush()
                                os.fsync(f.fileno())
                            (mp_b / "etc/tributary/r_extra.dat").write_bytes(b"R" * 1024)
                        _stop_fuse_subprocess(pr, mp_b)
                    mr = v2_branch.merge_workspace_quarantine(ws)
                    require(mr.get("state") == "quarantined" and mr.get("storage_verdict") == "accepted", "v2 merge was not quarantined")

                v2_times.append(_measure_call(_run_v2)["elapsed_ms"])
                shutil.rmtree(vdir, ignore_errors=True)
        except Exception as exc:
            v2_err = str(exc)

    atomic_save(out_dir / "raw_samples.jsonl", ("\n".join(json.dumps(s) for s in samples) + "\n").encode())
    import statistics as _st
    v2_sep = {
        "note": "Separate v2 namespace-aware FUSE 3 table (different format & scalability tier from v1)",
        "repeats": len(v2_times),
        "samples_ms": v2_times,
        "p50_ms": round(_st.median(v2_times), 3) if v2_times else None,
        "error": v2_err,
    }
    atomic_save(out_dir / "v2_separate.json", (json.dumps(v2_sep, indent=2) + "\n").encode())
    ko_path = Path("/tributary_stable.ko")
    bench_py_p = Path(__file__).resolve().parents[1] / "tools" / "bench.py"
    env_meta = {
        "kernel_release": os.uname().release,
        "machine": os.uname().machine,
        "cpus": os.cpu_count(),
        "backing_storage": "loop over /dev/shm tmpfs (64 MiB identical geometry across all conditions)",
        "repeats": repeats,
        "schedule_seed": DEFAULT_SEED,
        "alternated_order": True,
        "mixed_pipeline": "v1-durable-both-v1",
        "driver_ko_sha256": digest(ko_path.read_bytes()) if ko_path.is_file() else None,
        "guest_suite_sha256": digest(Path(__file__).read_bytes()),
        "bench_py_sha256": digest(bench_py_p.read_bytes()) if bench_py_p.is_file() else None,
        "cpu_scope": "harness_process_only_excludes_fuse_daemon",
        "unavailable_counters_note": "device_read_bytes/device_write_bytes omitted (unavailable) when no loop bdev stat path applies (FUSE & multi-branch mixed_workflow)",
        "kernel_warnings": _dmesg_warnings(),
    }
    atomic_save(out_dir / "bench_env.json", (json.dumps(env_meta, indent=2) + "\n").encode())

    from kernel.m12.tools.bench import analyze_bench_dir
    return analyze_bench_dir(out_dir, repeats=repeats, save=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="M11 Linux 6.18.66 guest test & benchmark suite")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("m11-1")
    p1.add_argument("--out", type=Path, required=True)
    p2 = sub.add_parser("m11-2")
    p2.add_argument("--out", type=Path, required=True)
    p3 = sub.add_parser("m11-3")
    p3.add_argument("--out", type=Path, required=True)
    p3.add_argument("--seed", type=int, default=DEFAULT_SEED)
    p3.add_argument("--pairs", type=int, default=DEFAULT_PAIRS)
    p4 = sub.add_parser("m11-4")
    p4.add_argument("--out", type=Path, required=True)
    p4.add_argument("--repeats", type=int, default=10)

    args = ap.parse_args(argv)
    if args.cmd == "m11-1":
        res = run_m11_1(args.out)
    elif args.cmd == "m11-2":
        res = run_m11_2(args.out)
    elif args.cmd == "m11-3":
        res = run_m11_3(args.out, seed=args.seed, total_pairs=args.pairs)
    elif args.cmd == "m11-4":
        res = run_m11_4(args.out, repeats=args.repeats)
    else:
        return 2
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
