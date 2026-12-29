# M12 · guest.py

Source from a disposable lab. The drivers use dedicated scratch devices and manage machines on their cluster. The offline replay checks these bytes without running this code.

````python
#!/usr/bin/env python3
"""In-guest helper ONLY for branch authoring, raw disk deposit/export, and off-worker pre-boot digest checks.
NEVER used inside M12.4 cold-boot EFI native-root consumers (consumers run /srv/app/eval directly as PID 1!).
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import lzma
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, "/opt/tributary")

from merge import digest
from kernel.m11.tools.controller import NativeBranchSession

VOL_SIZE = 64 << 20
M12_DECLARED_DIRS = ["", "app", "dev", "etc", "etc/tributary", "proc", "srv", "srv/app", "sys"]
KO_PATH = Path("/opt/tributary/tributary_stable_m12.ko")
SYS_FINIT_MODULE = 313


def _dev_size(path: str) -> int:
    with open(path, "rb") as f:
        return f.seek(0, os.SEEK_END)


def _list_devs() -> dict[str, int]:
    out = {}
    for p in sorted(Path("/sys/block").iterdir()):
        if not p.name.startswith(("vd", "sd", "nvme")):
            continue
        dev = f"/dev/{p.name}"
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
    if "tributary_stable" not in Path("/proc/filesystems").read_text():
        raise RuntimeError("tributary_stable not registered")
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
    if op == "write_raw_chunk":
        path = req["path"]
        off = int(req["offset"])
        data = sys.stdin.buffer.read()
        assert len(data) == int(req["length"])
        with open(path, "r+b", buffering=0) as f:
            f.seek(off)
            f.write(data)
            f.flush()
        print(json.dumps({"ok": True}))
        return 0
    if op == "sync_verify":
        subprocess.run(["sync"], check=True)
        info = _inspect_dev(req["path"], int(req["size"]))
        assert info["sha256"] == req["sha"], f"post-write verify mismatch: {info['sha256']} != {req['sha']}"
        print(json.dumps({"sha": info["sha256"]}))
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
        mp = Path("/mnt/branch")
        rec_p = Path(f"/tmp/{side}.receipt.json")
        rec_p.unlink(missing_ok=True)
        sess = NativeBranchSession(
            manifest=manifest,
            side=side,
            block_device=dev_path,
            receipt_path=rec_p,
            mountpoint=mp,
            declared_dirs=M12_DECLARED_DIRS,
            mode=req.get("mode", "cached"),
            validate_mode="strict",
            trace_block_io=True,
        )
        open_info = sess.open()
        subprocess.run(["sh", "-eu", "-c", req["script"]], cwd=str(mp), check=True)
        seal_info = sess.seal()
        subprocess.run(["sync"], check=True)
        print(json.dumps({
            "driver": drv,
            "open": open_info,
            "receipt": seal_info["receipt"],
            "image_sha256": seal_info["image_sha256"],
            "block_io": seal_info["block_io"],
            "mountinfo": seal_info["mountinfo"],
            "fuse_processes": _fuse_processes(),
        }))
        return 0

    raise ValueError(f"unknown op: {op!r}")


if __name__ == "__main__":
    raise SystemExit(main())
````
