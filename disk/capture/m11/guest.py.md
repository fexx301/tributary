# M11 · guest.py

Source from a disposable lab. The drivers use dedicated scratch devices and manage machines on their cluster. The offline replay checks these bytes without running this code.

````python
#!/usr/bin/env python3
"""In-guest helper for M11.5 Live Virtax Native Secondary Volume Proof.

Runs inside airgapped Virtax 0.1.21 Linux 6.18.66 OCI guests.
Loads `tributary_stable.ko` cleanly via finit_module(2) (flags=0, zero forced loading),
mounts real virtio-blk secondary volumes with native `-t tributary_stable` (ZERO FUSE!),
and runs unmodified shell workloads (branch VMs) or unchanged static Lua `/box selftest-once`
(fresh worker-1 consumer VMs).
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import lzma
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, "/opt/tributary")

from merge import digest
from stable import layout
from kernel.m11.tools.controller import NativeBranchSession, get_mountinfo_line

VOL_SIZE = 64 << 20
DECLARED_DIRS = ["", "app", "etc", "etc/tributary", "srv", "srv/app"]
KO_PATH = Path("/opt/tributary/tributary_stable.ko")
SYS_FINIT_MODULE = 313


def _dev_size(path: str) -> int:
    with open(path, "rb") as f:
        return f.seek(0, os.SEEK_END)


def _list_devs() -> dict[str, int]:
    out = {}
    for p in sorted(Path("/sys/block").iterdir()):
        name = p.name
        if not name.startswith(("vd", "sd", "nvme")):
            continue
        dev = f"/dev/{name}"
        if os.path.exists(dev):
            try:
                out[dev] = _dev_size(dev)
            except OSError:
                pass
    return out


def _inspect_dev(path: str, size: int) -> dict:
    h = hashlib.sha256()
    left = size
    with open(path, "rb", buffering=0) as f:
        while left > 0:
            chunk = f.read(min(1 << 20, left))
            if not chunk:
                raise RuntimeError("short read inspecting device")
            h.update(chunk)
            left -= len(chunk)
    return {"path": path, "size": size, "sha256": h.hexdigest()}


def _fuse_processes() -> list[str]:
    found = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            comm = (p / "comm").read_text().strip()
            cmd = (p / "cmdline").read_bytes().decode("utf-8", "replace")
            if "fuse" in comm.lower() or "pyfuse3" in cmd.lower() or "fusermount" in cmd.lower():
                found.append(f"{p.name}:{comm}")
        except OSError:
            pass
    return found


def _ensure_driver_loaded() -> dict:
    mods = Path("/proc/modules").read_text()
    if "tributary_stable " not in mods:
        libc = ctypes.CDLL(None, use_errno=True)
        fd = os.open(str(KO_PATH), os.O_RDONLY)
        try:
            rc = libc.syscall(SYS_FINIT_MODULE, fd, b"", 0)
            err = ctypes.get_errno() if rc != 0 else 0
        finally:
            os.close(fd)
        if rc != 0:
            raise RuntimeError(f"finit_module failed: rc={rc} errno={err} ({os.strerror(err)})")
    fs_text = Path("/proc/filesystems").read_text()
    if "tributary_stable" not in fs_text:
        raise RuntimeError("tributary_stable not registered in /proc/filesystems")
    return {
        "ok": True,
        "uname_r": os.uname().release,
        "uname_m": os.uname().machine,
        "proc_version": Path("/proc/version").read_text().strip(),
        "ko_sha256": digest(KO_PATH.read_bytes()),
        "fuse_processes": _fuse_processes(),
    }


def main() -> int:
    req = json.loads(sys.argv[1])
    op = req["op"]

    if op == "list":
        print(json.dumps({"devices": _list_devs()}))
        return 0

    if op == "inspect":
        print(json.dumps(_inspect_dev(req["path"], int(req["size"]))))
        return 0

    if op == "chunk":
        mode = "wb" if int(req["index"]) == 0 else "ab"
        with open("/tmp/deposit.xz", mode) as f:
            f.write(base64.b64decode(req["data"]))
        print(json.dumps({"ok": True}))
        return 0

    if op == "write":
        path = req["path"]
        size = int(req["size"])
        if req.get("old"):
            cur = _inspect_dev(path, size)["sha256"]
            assert cur == req["old"], f"old sha mismatch: {cur} != {req['old']}"
        raw = lzma.decompress(Path("/tmp/deposit.xz").read_bytes())
        assert len(raw) == size
        got_sha = digest(raw)
        assert got_sha == req["sha"], f"decompressed sha mismatch: {got_sha} != {req['sha']}"
        with open(path, "r+b", buffering=0) as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        subprocess.run(["sync"], check=True)
        chk = _inspect_dev(path, size)["sha256"]
        assert chk == req["sha"], f"post-write verify mismatch: {chk} != {req['sha']}"
        Path("/tmp/deposit.xz").unlink(missing_ok=True)
        print(json.dumps({"sha": chk}))
        return 0

    if op == "export":
        path = req["path"]
        size = int(req["size"])
        with open(path, "rb", buffering=0) as f:
            raw = f.read(size)
        assert len(raw) == size
        sha = digest(raw)
        comp = lzma.compress(raw, preset=1)
        print(json.dumps({"sha": sha, "data": base64.b64encode(comp).decode()}))
        return 0

    if op == "probe_driver":
        print(json.dumps(_ensure_driver_loaded()))
        return 0

    if op == "run_native_branch":
        drv = _ensure_driver_loaded()
        assert drv["fuse_processes"] == [], f"unexpected FUSE process: {drv['fuse_processes']}"
        dev_path = req["data_path"]
        manifest = req["manifest"]
        side = req["side"]
        mode = req.get("mode", "cached")
        prewarm_script = req.get("prewarm_script")
        script = req["script"]
        mp = Path("/mnt/branch")
        rec_p = Path(f"/tmp/{side}.receipt.json")
        rec_p.unlink(missing_ok=True)

        sess = NativeBranchSession(
            manifest=manifest,
            side=side,
            block_device=dev_path,
            receipt_path=rec_p,
            mountpoint=mp,
            declared_dirs=DECLARED_DIRS,
            mode=mode,
            unsafe_allow_prewarm=bool(prewarm_script),
            validate_mode="strict",
            trace_block_io=True,
        )
        open_info = sess.open()
        if prewarm_script:
            subprocess.run(["sh", "-eu", "-c", prewarm_script], cwd=str(mp), check=True)
            sess.reset_unsafe_prewarm_window()
        subprocess.run(["sh", "-eu", "-c", script], cwd=str(mp), check=True)
        seal_info = sess.seal()
        subprocess.run(["sync"], check=True)

        print(json.dumps({
            "driver": drv,
            "open": open_info,
            "receipt": seal_info["receipt"],
            "image_sha256": seal_info["image_sha256"],
            "block_io": seal_info["block_io"],
            "mountinfo": seal_info["mountinfo"],
            "deleted_history_diagnostic": seal_info["deleted_history_diagnostic"],
            "fuse_processes": _fuse_processes(),
        }))
        return 0

    if op == "consume_native_ro":
        drv = _ensure_driver_loaded()
        dev_path = req["data_path"]
        raw_info = _inspect_dev(dev_path, VOL_SIZE)
        mp = Path("/mnt/data")
        mp.mkdir(parents=True, exist_ok=True)
        opts = "ro,mode=cached,validate=strict,dirs=app:etc/tributary:srv/app,epoch_id=consumer_ro"
        subprocess.run(["mount", "-t", "tributary_stable", "-o", opts, dev_path, str(mp)], check=True)
        mi = get_mountinfo_line(mp)
        assert mi is not None and " - tributary_stable " in mi, f"bad consumer mountinfo: {mi}"

        # Bind-mount native secondary volume subtrees to /srv/app and /etc/tributary so UNCHANGED /box runs natively!
        Path("/srv/app").mkdir(parents=True, exist_ok=True)
        Path("/etc/tributary").mkdir(parents=True, exist_ok=True)
        subprocess.run(["mount", "--bind", str(mp / "srv/app"), "/srv/app"], check=True)
        subprocess.run(["mount", "--bind", str(mp / "etc/tributary"), "/etc/tributary"], check=True)

        try:
            # Verify RO enforcement on native secondary volume
            ro_enforced = False
            try:
                (mp / "srv/app/ro_probe.tmp").write_text("x")
            except OSError:
                ro_enforced = True
            assert ro_enforced, "consumer mount was NOT read-only!"

            # Hash every active payload file read directly through the native driver
            payload_shas = {}
            for p in sorted(mp.rglob("*")):
                if p.is_file():
                    rel = p.relative_to(mp).as_posix()
                    payload_shas[rel] = digest(p.read_bytes())

            # Run UNCHANGED static Lua /box selftest-once (zero expected-output args!)
            proc = subprocess.run(["/box", "selftest-once"], capture_output=True, text=True)
            out_txt = proc.stdout
            bs = out_txt.find("M10_BOOT_RECORD_BEGIN\n")
            be = out_txt.find("\nM10_BOOT_RECORD_END")
            assert bs >= 0 and be > bs, f"missing box record: rc={proc.returncode} out={out_txt[:400]} err={proc.stderr[:400]}"
            box_rec = json.loads(out_txt[bs + len("M10_BOOT_RECORD_BEGIN\n") : be])

            boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            fuse_procs = _fuse_processes()
            st_dev = os.stat(dev_path)
            obs = {
                "boot_id": boot_id,
                "kernel_release": drv["uname_r"],
                "driver_ko_sha256": drv["ko_sha256"],
                "fs_type": "tributary_stable",
                "device_path": dev_path,
                "device_major_minor": f"{os.major(st_dev.st_rdev)}:{os.minor(st_dev.st_rdev)}",
                "device_bytes": VOL_SIZE,
                "raw_device_sha256": raw_info["sha256"],
                "mountinfo": mi,
                "ro_enforced": ro_enforced,
                "fuse_processes": fuse_procs,
                "payload_sha256s": payload_shas,
                "app_ok": bool(box_rec.get("app_ok")),
                "app_result": box_rec.get("app_result", {}).get("result") if box_rec.get("app_ok") else None,
                "app_detail": box_rec.get("app_result"),
                "app_error": box_rec.get("app_error", ""),
                "exit_status": proc.returncode,
            }
        finally:
            subprocess.run(["umount", "/srv/app"], check=False)
            subprocess.run(["umount", "/etc/tributary"], check=False)
            subprocess.run(["umount", str(mp)], check=False)

        print(json.dumps(obs))
        return 0

    raise ValueError(f"unknown op: {op!r}")


if __name__ == "__main__":
    raise SystemExit(main())
````
