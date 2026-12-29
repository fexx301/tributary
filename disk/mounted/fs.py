"""Linux FUSE 3 daemon over v1 stable/ using pyfuse3 and Trio.

Keeps FUSE imports strictly inside this module so mounted/verify.py and mounted/branch.py
remain runnable offline without pyfuse3/trio.
"""
import errno
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal
from merge import read_file
from mounted.backend import MountedBackend, PosixError, ROOT_INODE, StatInfo
from mounted.branch import BranchSession, normalize_declared_dirs
from stable import layout
from stable.recorder import StableVolume


def _require_fuse():
    try:
        import pyfuse3
        import trio
    except ImportError as exc:
        raise RuntimeError(
            "pyfuse3 and trio are required for Linux FUSE mounts (keep offline verifier FUSE-free)"
        ) from exc
    return pyfuse3, trio


def _stat_to_entry(pyfuse3, st: StatInfo):
    entry = pyfuse3.EntryAttributes()
    entry.st_ino = st.ino
    entry.generation = 0
    entry.entry_timeout = 0
    entry.attr_timeout = 0
    entry.st_mode = st.mode
    entry.st_nlink = st.nlink
    entry.st_uid = st.uid
    entry.st_gid = st.gid
    entry.st_rdev = 0
    entry.st_size = st.size
    entry.st_blksize = layout.BLOCK_SIZE
    entry.st_blocks = (st.size + 511) // 512
    # v1 stable format does not store timestamps; return deterministic epoch 0
    entry.st_atime_ns = 0
    entry.st_mtime_ns = 0
    entry.st_ctime_ns = 0
    return entry


def build_operations(backend: MountedBackend):
    pyfuse3, _ = _require_fuse()

    class StableFuseOps(pyfuse3.Operations):
        enable_writeback_cache = False
        enable_acl = False
        supports_dot_lookup = False

        def __init__(self, be: MountedBackend):
            super().__init__()
            self.be = be
            self.callback_counts: dict[str, int] = {}

        def _hit(self, name: str):
            self.callback_counts[name] = self.callback_counts.get(name, 0) + 1

        def _decode_name(self, raw: bytes) -> str:
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                raise pyfuse3.FUSEError(errno.EINVAL) from None

        async def lookup(self, parent_inode, name, ctx):
            self._hit("lookup")
            try:
                st = self.be.lookup(parent_inode, self._decode_name(name))
                return _stat_to_entry(pyfuse3, st)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def getattr(self, inode, ctx):
            self._hit("getattr")
            try:
                st = self.be.getattr(inode)
                return _stat_to_entry(pyfuse3, st)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def setattr(self, inode, attr, fields, fh, ctx):
            self._hit("setattr")
            try:
                size = attr.st_size if fields.update_size else None
                mode = attr.st_mode if fields.update_mode else None
                uid = attr.st_uid if fields.update_uid else None
                gid = attr.st_gid if fields.update_gid else None
                atime = attr.st_atime_ns if fields.update_atime else None
                mtime = attr.st_mtime_ns if fields.update_mtime else None
                ctime = attr.st_ctime_ns if fields.update_ctime else None
                st = self.be.setattr(
                    inode,
                    size=size,
                    mode=mode,
                    uid=uid,
                    gid=gid,
                    atime_ns=atime,
                    mtime_ns=mtime,
                    ctime_ns=ctime,
                )
                return _stat_to_entry(pyfuse3, st)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def create(self, parent_inode, name, mode, flags, ctx):
            self._hit("create")
            try:
                handle, st = self.be.create(
                    parent_inode,
                    self._decode_name(name),
                    mode,
                    flags,
                    uid=ctx.uid,
                    gid=ctx.gid,
                )
                fi = pyfuse3.FileInfo(fh=handle.fh, direct_io=True, keep_cache=False, nonseekable=False)
                return fi, _stat_to_entry(pyfuse3, st)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def open(self, inode, flags, ctx):
            self._hit("open")
            try:
                handle = self.be.open(inode, flags)
                return pyfuse3.FileInfo(fh=handle.fh, direct_io=True, keep_cache=False, nonseekable=False)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def read(self, fh, off, size):
            self._hit("read")
            try:
                return self.be.read(fh, off, size)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def write(self, fh, off, buf):
            self._hit("write")
            try:
                return self.be.write(fh, off, bytes(buf))
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def flush(self, fh):
            self._hit("flush")
            try:
                self.be.flush(fh)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def fsync(self, fh, datasync):
            self._hit("fsync")
            try:
                self.be.fsync(fh, datasync)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def release(self, fh):
            self._hit("release")
            try:
                self.be.release(fh)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def opendir(self, inode, ctx):
            self._hit("opendir")
            try:
                dh = self.be.opendir(inode)
                return dh.dh
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def readdir(self, fh, start_id, token):
            self._hit("readdir")
            try:
                entries = self.be.readdir(fh, start_id)
                for next_id, name, st in entries:
                    ok = pyfuse3.readdir_reply(token, name.encode("utf-8"), _stat_to_entry(pyfuse3, st), next_id)
                    if not ok:
                        break
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def releasedir(self, fh):
            self._hit("releasedir")
            try:
                self.be.releasedir(fh)
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def unlink(self, parent_inode, name, ctx):
            self._hit("unlink")
            try:
                self.be.unlink(parent_inode, self._decode_name(name))
            except PosixError as exc:
                raise pyfuse3.FUSEError(exc.errno) from None

        async def statfs(self, ctx):
            self._hit("statfs")
            st = pyfuse3.StatvfsData()
            st.f_bsize = layout.BLOCK_SIZE
            st.f_frsize = layout.BLOCK_SIZE
            st.f_blocks = layout.TOTAL_BLOCKS
            st.f_bfree = layout.TOTAL_BLOCKS
            st.f_bavail = layout.TOTAL_BLOCKS
            st.f_files = layout.SLOT_COUNT
            st.f_ffree = layout.SLOT_COUNT
            st.f_favail = layout.SLOT_COUNT
            st.f_namemax = layout.MAX_NAME_BYTES
            return st

        # ---- Explicitly refused unsupported POSIX operations ----

        async def rename(self, parent_inode_old, name_old, parent_inode_new, name_new, flags, ctx):
            self._hit("rename")
            err = self.be.unsupported(
                "rename",
                errno.EOPNOTSUPP,
                old=name_old.decode("utf-8", "replace"),
                new=name_new.decode("utf-8", "replace"),
            )
            raise pyfuse3.FUSEError(err.errno)

        async def symlink(self, parent_inode, name, target, ctx):
            self._hit("symlink")
            err = self.be.unsupported(
                "symlink",
                errno.EOPNOTSUPP,
                name=name.decode("utf-8", "replace"),
                target=target.decode("utf-8", "replace"),
            )
            raise pyfuse3.FUSEError(err.errno)

        async def readlink(self, inode, ctx):
            self._hit("readlink")
            err = self.be.unsupported("readlink", errno.EINVAL, inode=inode)
            raise pyfuse3.FUSEError(err.errno)

        async def link(self, inode, new_parent_inode, new_name, ctx):
            self._hit("link")
            err = self.be.unsupported("link", errno.EOPNOTSUPP, inode=inode, name=new_name.decode("utf-8", "replace"))
            raise pyfuse3.FUSEError(err.errno)

        async def mkdir(self, parent_inode, name, mode, ctx):
            self._hit("mkdir")
            err = self.be.unsupported("mkdir", errno.EOPNOTSUPP, name=name.decode("utf-8", "replace"))
            raise pyfuse3.FUSEError(err.errno)

        async def rmdir(self, parent_inode, name, ctx):
            self._hit("rmdir")
            err = self.be.unsupported("rmdir", errno.EOPNOTSUPP, name=name.decode("utf-8", "replace"))
            raise pyfuse3.FUSEError(err.errno)

        async def mknod(self, parent_inode, name, mode, rdev, ctx):
            self._hit("mknod")
            err = self.be.unsupported("mknod", errno.EOPNOTSUPP, name=name.decode("utf-8", "replace"), mode=oct(mode))
            raise pyfuse3.FUSEError(err.errno)

        async def getxattr(self, inode, name, ctx):
            self._hit("getxattr")
            # Kernel probes security.capability on root writes; return EOPNOTSUPP cleanly.
            xname = name.decode("utf-8", "replace")
            if xname != "security.capability":
                self.be.unsupported("getxattr", errno.EOPNOTSUPP, inode=inode, name=xname)
            raise pyfuse3.FUSEError(errno.EOPNOTSUPP)

        async def setxattr(self, inode, name, value, ctx):
            self._hit("setxattr")
            err = self.be.unsupported("setxattr", errno.EOPNOTSUPP, inode=inode, name=name.decode("utf-8", "replace"))
            raise pyfuse3.FUSEError(err.errno)

        async def listxattr(self, inode, ctx):
            self._hit("listxattr")
            err = self.be.unsupported("listxattr", errno.EOPNOTSUPP, inode=inode)
            raise pyfuse3.FUSEError(err.errno)

        async def removexattr(self, inode, name, ctx):
            self._hit("removexattr")
            err = self.be.unsupported("removexattr", errno.EOPNOTSUPP, inode=inode, name=name.decode("utf-8", "replace"))
            raise pyfuse3.FUSEError(err.errno)

    return StableFuseOps(backend)


def negotiated_settings(readonly: bool, mountpoint: Path) -> dict:
    pyfuse3, trio = _require_fuse()
    opts = set(pyfuse3.default_options)
    opts.add("fsname=tributary-stable-v1")
    opts.add("subtype=tributary-stable")
    if readonly:
        opts.add("ro")
    return {
        "kernel": " ".join(os.uname()),
        "python": sys.version.split()[0],
        "pyfuse3": pyfuse3.__version__,
        "trio": trio.__version__,
        "mountpoint": str(mountpoint),
        "mount_options": sorted(opts),
        "enable_writeback_cache": False,
        "enable_acl": False,
        "supports_dot_lookup": False,
        "direct_io": True,
        "keep_cache": False,
        "entry_timeout": 0,
        "attr_timeout": 0,
        "negative_lookup_cache": False,
        "serialized_workers": 1,
        "readonly": readonly,
    }


def serve_branch(
    workspace: Path,
    side: str,
    mountpoint: Path,
    *,
    readonly: bool = False,
    ready_file: Path | None = None,
    result_file: Path | None = None,
    kill_at: str | None = None,
) -> dict:
    """Mount a workspace branch via FUSE 3, serve until SIGTERM/unmount, then seal cleanly."""
    pyfuse3, trio = _require_fuse()
    mountpoint = Path(mountpoint).resolve()
    mountpoint.mkdir(parents=True, exist_ok=True)
    settings = negotiated_settings(readonly, mountpoint)

    session = BranchSession(workspace, side, readonly=readonly)
    vol = session.open(fuse_options=settings)
    backend = MountedBackend(
        vol,
        session.dirs,
        readonly=readonly,
        on_fsync=session.fsync_staging,
        on_reject=session.record_rejection,
        default_uid=os.getuid(),
        default_gid=os.getgid(),
    )
    ops = build_operations(backend)
    opts = set(settings["mount_options"])

    def _checkpoint(stage: str):
        if kill_at and stage == kill_at:
            os.kill(os.getpid(), signal.SIGKILL)

    initialized = False
    try:
        pyfuse3.init(ops, str(mountpoint), opts)
        initialized = True

        # Record mountinfo line for this mountpoint
        try:
            for line in Path("/proc/self/mountinfo").read_text().splitlines():
                if f" {mountpoint} " in line:
                    settings["mountinfo"] = line
                    session.fuse_options["mountinfo"] = line
                    break
        except OSError:
            pass

        if ready_file is not None:
            Path(ready_file).write_text(json.dumps({"pid": os.getpid(), "mountpoint": str(mountpoint), "settings": settings}))

        async def _run():
            with trio.open_signal_receiver(signal.SIGTERM, signal.SIGINT) as sigs:
                async with trio.open_nursery() as nursery:
                    async def _watch_signals():
                        async for _sig in sigs:
                            pyfuse3.terminate()
                            break

                    nursery.start_soon(_watch_signals)
                    await pyfuse3.main(min_tasks=1, max_tasks=1)
                    nursery.cancel_scope.cancel()

        trio.run(_run)
    except BaseException as exc:
        if initialized:
            try:
                pyfuse3.close(unmount=True)
            except Exception:
                pass
            initialized = False
        session.abort(f"{type(exc).__name__}: {exc}")
        raise
    finally:
        if initialized:
            pyfuse3.close(unmount=True)

    # Check if any handles leaked open (normal close releases all handles before unmount)
    session.fuse_options["callback_counts"] = dict(ops.callback_counts)
    session.fuse_options["open_handles_at_shutdown"] = len(backend.open_files)
    summary = session.seal(checkpoint=_checkpoint)
    summary["callback_counts"] = dict(ops.callback_counts)
    if result_file is not None:
        Path(result_file).write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def serve_readonly_image(
    image_path: Path,
    mountpoint: Path,
    dirs: list[str] | None = None,
    ready_file: Path | None = None,
) -> dict:
    """Mount any standalone sealed v1 stable image read-only via FUSE 3 (for candidate/post-seal checks)."""
    pyfuse3, trio = _require_fuse()
    raw = read_file(image_path, expected=layout.IMAGE_SIZE)
    cat = layout.validate_image(raw)
    if dirs is None:
        # Derive implicit parent directories from validated catalog for read-only inspection
        found_dirs = {""}
        for name in cat.files:
            if "/" in name:
                parts = name.split("/")[:-1]
                cur = parts[0]
                found_dirs.add(cur)
                for p in parts[1:]:
                    cur = f"{cur}/{p}"
                    found_dirs.add(cur)
        declared = sorted(found_dirs)
    else:
        declared = normalize_declared_dirs(dirs)

    mountpoint = Path(mountpoint).resolve()
    mountpoint.mkdir(parents=True, exist_ok=True)
    settings = negotiated_settings(True, mountpoint)
    vol = StableVolume(bytearray(raw), tracked=False)
    backend = MountedBackend(vol, declared, readonly=True, default_uid=os.getuid(), default_gid=os.getgid())
    ops = build_operations(backend)
    opts = set(settings["mount_options"])

    initialized = False
    try:
        pyfuse3.init(ops, str(mountpoint), opts)
        initialized = True
        if ready_file is not None:
            Path(ready_file).write_text(json.dumps({"pid": os.getpid(), "mountpoint": str(mountpoint), "settings": settings}))

        async def _run():
            with trio.open_signal_receiver(signal.SIGTERM, signal.SIGINT) as sigs:
                async with trio.open_nursery() as nursery:
                    async def _watch_signals():
                        async for _sig in sigs:
                            pyfuse3.terminate()
                            break

                    nursery.start_soon(_watch_signals)
                    await pyfuse3.main(min_tasks=1, max_tasks=1)
                    nursery.cancel_scope.cancel()

        trio.run(_run)
    finally:
        if initialized:
            pyfuse3.close(unmount=True)
    return {"status": "unmounted", "image": str(image_path), "callback_counts": dict(ops.callback_counts)}


def unmount_path(mountpoint: Path, timeout: float = 10.0) -> None:
    """Cleanly unmount a FUSE 3 mountpoint via fusermount3 -u."""
    mp = Path(mountpoint).resolve()
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        p = subprocess.run(["fusermount3", "-u", str(mp)], capture_output=True, text=True)
        if p.returncode == 0:
            return
        last_err = p.stderr.strip()
        if "not found in /etc/mtab" in last_err or "not mounted" in last_err:
            return
        time.sleep(0.15)
    raise RuntimeError(f"failed to unmount {mp}: {last_err}")
