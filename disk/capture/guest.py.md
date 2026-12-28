# guest.py

Source recorded for the isolated Virtax run. Read only. The lab controller clears all existing machines on its cluster and the guest helpers write disposable block devices. The offline replay checks these source bytes and never runs them.

````python
"""Guest helper inside Virtax branch worker VMs and helper VMs (writer/exporter/diskcheck).

NEVER installed or executed on the 6 cold-booted single-disk consumer VMs!
"""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import platform
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time

sys.path.insert(0, "/opt/tributary")

VOL_SIZE = 64 << 20
VOL_MAGIC = b"TRIBV2VL"


def devices() -> dict[str, int]:
    result = {}
    for p in Path("/dev").iterdir():
        if p.is_symlink() or not stat.S_ISBLK(p.stat().st_mode):
            continue
        try:
            with p.open("rb", buffering=0) as f:
                b = struct.unpack("Q", fcntl.ioctl(f.fileno(), 0x80081272, bytes(8)))[0]
        except OSError:
            continue
        result[str(p)] = b
    return result


def safe_dev(path: str, expected_size: int) -> str:
    st = os.stat(path)
    assert stat.S_ISBLK(st.st_mode) and devices()[path] == expected_size, f"bad blk dev {path}"
    dev = f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"
    assert not any(l.split()[2] == dev for l in open("/proc/self/mountinfo")), f"device {path} is mounted!"
    return path


def read_dev(path: str, size: int) -> bytes:
    with open(safe_dev(path, size), "rb", buffering=0) as f:
        data = f.read(size)
        assert len(data) == size
        return data


def write_dev(path: str, data: bytes, expected_size: int) -> None:
    assert len(data) == expected_size
    with open(safe_dev(path, expected_size), "r+b", buffering=0) as f:
        assert f.write(data) == expected_size
        os.fsync(f.fileno())
    assert read_dev(path, expected_size) == data


def safe_extract(tf: tarfile.TarFile, dst: Path) -> None:
    for m in tf.getmembers():
        assert not m.name.startswith("/") and ".." not in Path(m.name).parts, f"unsafe tar path: {m.name}"
    tf.extractall(dst)


def unpack_volume(raw: bytes, dst: Path) -> None:
    assert len(raw) == VOL_SIZE and raw[:8] == VOL_MAGIC, "bad v2 volume magic"
    ln = struct.unpack(">Q", raw[8:16])[0]
    want = raw[16:48]
    payload = raw[48 : 48 + ln]
    assert hashlib.sha256(payload).digest() == want, "corrupt v2 volume payload digest"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tf:
        safe_extract(tf, dst)


def pack_volume(ws_dir: Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        for p in sorted(ws_dir.rglob("*")):
            if p.name.startswith("."):
                continue
            tf.add(p, arcname=p.relative_to(ws_dir).as_posix(), recursive=False)
    payload = buf.getvalue()
    header = VOL_MAGIC + struct.pack(">Q", len(payload)) + hashlib.sha256(payload).digest()
    assert len(header) + len(payload) <= VOL_SIZE
    return header + payload + bytes(VOL_SIZE - len(header) - len(payload))


@contextmanager
def mounted_v2_guest(ws_dir: Path, side: str):
    td = tempfile.TemporaryDirectory(prefix=f"v2f-{side}-")
    td_p = Path(td.name)
    mnt = td_p / "mnt"
    mnt.mkdir()
    ready = td_p / "ready.json"
    receipt = td_p / "receipt.json"
    env = dict(os.environ, PYTHONPATH="/opt/tributary")
    cmd = [
        sys.executable, "-B", "-m", "v2.fs",
        "--workspace", str(ws_dir),
        "--mountpoint", str(mnt),
        "--side", side,
        "--ready-file", str(ready),
        "--receipt-file", str(receipt),
    ]
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    info = {"ready": None, "receipt": None}
    try:
        deadline = time.monotonic() + 20.0
        while not ready.is_file():
            if proc.poll() is not None:
                o, e = proc.communicate(timeout=5)
                raise RuntimeError(f"v2.fs exited early ({proc.returncode}): {e}\n{o}")
            if time.monotonic() > deadline:
                proc.kill()
                proc.communicate(timeout=5)
                raise TimeoutError("v2.fs mount timeout in Virtax guest")
            time.sleep(0.05)
        info["ready"] = json.loads(ready.read_text())
        yield mnt, info
    finally:
        unmounted = False
        for _ in range(40):
            if proc.poll() is not None:
                unmounted = True
                break
            r = subprocess.run(["fusermount3", "-u", str(mnt)], check=False, capture_output=True)
            if r.returncode == 0:
                unmounted = True
                break
            time.sleep(0.05)
        if not unmounted and proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=15)
        if proc.returncode != 0:
            subprocess.run(["fusermount3", "-uz", str(mnt)], check=False, capture_output=True)
            raise RuntimeError(f"v2.fs unmount failed ({proc.returncode}): {err}")
        if receipt.is_file():
            info["receipt"] = json.loads(receipt.read_text())
        td.cleanup()


def drive(req: dict) -> dict:
    op = req["op"]
    if op == "list":
        return {"devices": devices()}
    if op == "probe_fuse_and_install":
        fs_txt = Path("/proc/filesystems").read_text()
        has_fuse_fs = any(line.split()[-1] == "fuse" for line in fs_txt.splitlines() if line.strip())
        if has_fuse_fs and not Path("/dev/fuse").exists():
            subprocess.run(["mknod", "-m", "666", "/dev/fuse", "c", "10", "229"], stdout=subprocess.DEVNULL, check=True)
        has_dev_fuse = Path("/dev/fuse").exists() and stat.S_ISCHR(Path("/dev/fuse").stat().st_mode)
        if not has_fuse_fs or not has_dev_fuse:
            return {"ok": False, "kernel": platform.release(), "has_fuse_fs": has_fuse_fs, "has_dev_fuse": has_dev_fuse}
        env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        for _ in range(10):
            r = subprocess.run(["apt-get", "-qq", "-o", "Acquire::Retries=3", "update"], env=env, capture_output=True, text=True)
            if r.returncode == 0:
                break
            time.sleep(2)
        else:
            raise RuntimeError(f"apt-get update failed: {r.stderr}")
        subprocess.run(
            ["apt-get", "-qq", "-o", "Acquire::Retries=3", "-y", "install",
             "fuse3", "libfuse3-dev", "gcc", "libc6-dev", "pkg-config", "python3-dev"],
            env=env, stdout=subprocess.DEVNULL, check=True,
        )
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q", "--no-cache-dir", "pyfuse3==3.4.0", "trio==0.27.0"],
            stdout=subprocess.DEVNULL, check=True,
        )
        py_mods = subprocess.run(
            [sys.executable, "-B", "-c", "import pyfuse3, trio, json; print(json.dumps({'pyfuse3': pyfuse3.__version__, 'trio': trio.__version__}))"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        fm_ver = subprocess.run(["fusermount3", "--version"], capture_output=True, text=True, check=True).stdout.strip()
        os.sync()
        return {
            "ok": True,
            "kernel": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "has_fuse_fs": has_fuse_fs,
            "has_dev_fuse": has_dev_fuse,
            "fusermount3": fm_ver,
            "python_deps": json.loads(py_mods),
        }
    if op == "inspect":
        sz = req.get("size", VOL_SIZE)
        b = read_dev(req["path"], sz)
        return {"sha256": hashlib.sha256(b).hexdigest(), "length": len(b)}
    if op == "chunk":
        mode = "wb" if req["index"] == 0 else "ab"
        with open("/tmp/new-xz", mode) as f:
            f.write(base64.b64decode(req["data"]))
        return {"index": req["index"]}
    if op == "write":
        sz = req.get("size", VOL_SIZE)
        img = lzma.decompress(Path("/tmp/new-xz").read_bytes())
        assert hashlib.sha256(img).hexdigest() == req["sha"]
        assert req["old"] == hashlib.sha256(read_dev(req["path"], sz)).hexdigest()
        write_dev(req["path"], img, sz)
        return {"sha": hashlib.sha256(read_dev(req["path"], sz)).hexdigest()}
    if op == "export":
        sz = req.get("size", VOL_SIZE)
        b = read_dev(req["path"], sz)
        return {"sha": hashlib.sha256(b).hexdigest(), "data": base64.b64encode(lzma.compress(b, preset=1)).decode()}
    if op == "run_branch":
        data_dev = safe_dev(req["data_path"], VOL_SIZE)
        raw = read_dev(data_dev, VOL_SIZE)
        assert hashlib.sha256(raw).hexdigest() == req["base_vol_sha256"], "base v2 volume hash drift"

        ws = Path("/tmp/branch_ws")
        unpack_volume(raw, ws)
        (ws / "manifest.json").write_text(json.dumps(req["manifest"], sort_keys=True, separators=(",", ":")))

        with mounted_v2_guest(ws, req["side"]) as (mnt, minfo):
            proc = subprocess.run(["/bin/bash", "-euo", "pipefail", "-c", req["script"]], cwd=mnt, capture_output=True, text=True)
            assert proc.returncode == 0, f"branch script failed: {proc.stderr}"

        receipt = minfo["receipt"]
        assert receipt and receipt.get("state") == "sealed" and receipt.get("complete") is True
        packed = pack_volume(ws)
        write_dev(data_dev, packed, VOL_SIZE)
        return {
            "vol_sha256": hashlib.sha256(packed).hexdigest(),
            "receipt": receipt,
        }
    raise ValueError(f"unknown guest op: {op}")


if __name__ == "__main__":
    print(json.dumps(drive(json.loads(sys.argv[1]))))
````
