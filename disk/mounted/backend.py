"""Pure-Python tracked POSIX filesystem semantics over StableVolume.

Used directly by the Linux FUSE 3 daemon (mounted/fs.py) and tested directly on macOS and Linux.
Every mutable/metadata operation passes through the single session StableVolume recorder.
"""
from dataclasses import dataclass
import errno
import os
import stat
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal
from stable import layout
from stable.recorder import StableVolume

ROOT_INODE = 1
FILE_INODE_BASE = 10000


class PosixError(Exception):
    def __init__(self, err: int, message: str = ""):
        super().__init__(message or os.strerror(err))
        self.errno = err


@dataclass(frozen=True)
class StatInfo:
    ino: int
    mode: int  # includes S_IFDIR or S_IFREG
    uid: int
    gid: int
    size: int
    nlink: int


@dataclass
class OpenFileHandle:
    fh: int
    ino: int
    path: str
    flags: int
    writable: bool
    append: bool


@dataclass
class OpenDirHandle:
    dh: int
    ino: int
    path: str
    entries: list[tuple[str, StatInfo]]


class MountedBackend:
    """Serialized POSIX backend backed by one StableVolume and an immutable directory set."""

    def __init__(
        self,
        volume: StableVolume,
        declared_dirs: list[str],
        readonly: bool = False,
        on_fsync=None,
        on_reject=None,
        default_uid: int = 0,
        default_gid: int = 0,
    ):
        self.vol = volume
        self.readonly = readonly
        self._on_fsync = on_fsync
        self._on_reject = on_reject
        self.default_uid = default_uid
        self.default_gid = default_gid
        self.rejected_ops: list[dict] = []

        # Immutable directory table: "" -> 1, subdirs -> 2..
        self.dir_paths: list[str] = sorted(set(declared_dirs) | {""})
        self.dir_set: set[str] = set(self.dir_paths)
        self.dir_to_ino: dict[str, int] = {}
        self.ino_to_dir: dict[int, str] = {}
        next_dir_ino = ROOT_INODE
        for d in self.dir_paths:
            self.dir_to_ino[d] = next_dir_ino
            self.ino_to_dir[next_dir_ino] = d
            next_dir_ino += 1
        assert self.dir_to_ino[""] == ROOT_INODE

        # Dynamic stable inode table for regular files seen during this session
        self._next_file_ino = FILE_INODE_BASE
        self.path_to_ino: dict[str, int] = {}
        self.ino_to_path: dict[int, str] = {}

        # Open file and directory handles
        self._next_fh = 1
        self.open_files: dict[int, OpenFileHandle] = {}
        self.ino_open_counts: dict[int, int] = {}
        self._next_dh = 1
        self.open_dirs: dict[int, OpenDirHandle] = {}

    def _reject(self, op: str, err: int, **detail) -> PosixError:
        rec = {"op": op, "errno": err, **detail}
        self.rejected_ops.append(rec)
        if self._on_reject is not None:
            self._on_reject(op, rec)
        return PosixError(err, f"{op}: {detail}")

    def _join(self, parent_ino: int, name: str) -> str:
        if parent_ino not in self.ino_to_dir:
            raise PosixError(errno.ENOTDIR, f"parent inode {parent_ino} is not a directory")
        if not name or "/" in name or "\x00" in name or name in (".", ".."):
            raise self._reject("path", errno.EINVAL, parent_ino=parent_ino, name=name)
        parent = self.ino_to_dir[parent_ino]
        full = f"{parent}/{name}" if parent else name
        try:
            layout.validate_name(full)
        except Refusal as exc:
            raise self._reject("validate_name", errno.EINVAL, path=full, reason=str(exc)) from None
        return full

    def _ensure_file_ino(self, path: str) -> int:
        ino = self.path_to_ino.get(path)
        if ino is None:
            ino = self._next_file_ino
            self._next_file_ino += 1
            self.path_to_ino[path] = ino
            self.ino_to_path[ino] = path
        return ino

    def _dir_stat(self, ino: int) -> StatInfo:
        return StatInfo(
            ino=ino,
            mode=stat.S_IFDIR | 0o755,
            uid=self.default_uid,
            gid=self.default_gid,
            size=4096,
            nlink=2,
        )

    def _file_stat_from_dict(self, path: str, st: dict) -> StatInfo:
        ino = self._ensure_file_ino(path)
        return StatInfo(
            ino=ino,
            mode=stat.S_IFREG | st["mode"],
            uid=st["uid"],
            gid=st["gid"],
            size=st["size"],
            nlink=1,
        )

    def _stat_file_strict(self, path: str, op: str) -> dict | None:
        """Query StableVolume.stat_file; NEVER convert a SlotCollision into ENOENT."""
        try:
            return self.vol.stat_file(path)
        except layout.SlotCollision as exc:
            raise self._reject(
                op,
                errno.EIO,
                path=path,
                slot=layout.slot_for_name(path),
                reason=str(exc),
                collision=True,
            ) from None
        except Refusal as exc:
            raise self._reject(op, errno.EINVAL, path=path, reason=str(exc)) from None

    # ---- Core POSIX / FUSE callbacks ----

    def lookup(self, parent_ino: int, name: str) -> StatInfo:
        full = self._join(parent_ino, name)
        if full in self.dir_set:
            return self._dir_stat(self.dir_to_ino[full])
        st = self._stat_file_strict(full, "lookup")
        if st is None:
            raise PosixError(errno.ENOENT, full)
        return self._file_stat_from_dict(full, st)

    def getattr(self, ino: int) -> StatInfo:
        if ino in self.ino_to_dir:
            return self._dir_stat(ino)
        path = self.ino_to_path.get(ino)
        if path is None:
            raise PosixError(errno.ENOENT, f"unknown inode {ino}")
        st = self._stat_file_strict(path, "getattr")
        if st is None:
            raise PosixError(errno.ENOENT, path)
        return self._file_stat_from_dict(path, st)

    def create(self, parent_ino: int, name: str, mode: int, flags: int, uid: int = 0, gid: int = 0) -> tuple[OpenFileHandle, StatInfo]:
        if self.readonly:
            raise self._reject("create", errno.EROFS, parent_ino=parent_ino, name=name)
        full = self._join(parent_ino, name)
        if full in self.dir_set:
            raise self._reject("create", errno.EEXIST, path=full, reason="matches declared directory")
        if mode & 0o7000:
            raise self._reject("create", errno.EOPNOTSUPP, path=full, mode=oct(mode), reason="special mode bits unsupported")
        # Check occupancy first; SlotCollision raises EIO/ENOSPC, NEVER silent overwrite!
        try:
            existing = self.vol.stat_file(full)
        except layout.SlotCollision as exc:
            raise self._reject(
                "create",
                errno.ENOSPC,
                path=full,
                slot=layout.slot_for_name(full),
                reason=str(exc),
                collision=True,
            ) from None
        if existing is not None:
            raise PosixError(errno.EEXIST, full)

        perm = mode & 0o777
        try:
            self.vol.write_file(full, b"", mode=perm, uid=uid, gid=gid)
        except layout.SlotCollision as exc:
            raise self._reject("create", errno.ENOSPC, path=full, slot=layout.slot_for_name(full), reason=str(exc), collision=True) from None
        except Refusal as exc:
            raise self._reject("create", errno.EINVAL, path=full, reason=str(exc)) from None

        st = self._stat_file_strict(full, "create_stat")
        assert st is not None
        sinfo = self._file_stat_from_dict(full, st)
        fh = self._alloc_handle(sinfo.ino, full, flags, force_writable=True)
        return fh, sinfo

    def _alloc_handle(self, ino: int, path: str, flags: int, force_writable: bool = False) -> OpenFileHandle:
        accmode = flags & os.O_ACCMODE
        writable = force_writable or (accmode in (os.O_WRONLY, os.O_RDWR))
        append = bool(flags & os.O_APPEND)
        fh_id = self._next_fh
        self._next_fh += 1
        handle = OpenFileHandle(fh=fh_id, ino=ino, path=path, flags=flags, writable=writable, append=append)
        self.open_files[fh_id] = handle
        self.ino_open_counts[ino] = self.ino_open_counts.get(ino, 0) + 1
        return handle

    def open(self, ino: int, flags: int) -> OpenFileHandle:
        if ino in self.ino_to_dir:
            raise PosixError(errno.EISDIR)
        path = self.ino_to_path.get(ino)
        if path is None:
            raise PosixError(errno.ENOENT)
        accmode = flags & os.O_ACCMODE
        wants_write = accmode in (os.O_WRONLY, os.O_RDWR) or bool(flags & os.O_TRUNC)
        if self.readonly and wants_write:
            raise self._reject("open", errno.EROFS, path=path, flags=flags)
        st = self._stat_file_strict(path, "open")
        if st is None:
            raise PosixError(errno.ENOENT, path)
        if flags & os.O_TRUNC:
            # Preserve ownership and mode on content truncation!
            self.vol.write_file(path, b"", mode=st["mode"], uid=st["uid"], gid=st["gid"])
        return self._alloc_handle(ino, path, flags)

    def read(self, fh: int, offset: int, size: int) -> bytes:
        handle = self.open_files.get(fh)
        if handle is None:
            raise PosixError(errno.EBADF)
        if offset < 0 or size < 0:
            raise PosixError(errno.EINVAL)
        try:
            data = self.vol.read_file(handle.path)
        except layout.SlotCollision as exc:
            raise self._reject("read", errno.EIO, path=handle.path, reason=str(exc), collision=True) from None
        if data is None:
            raise PosixError(errno.ENOENT, handle.path)
        if offset >= len(data) or size == 0:
            return b""
        return data[offset : offset + size]

    def write(self, fh: int, offset: int, buf: bytes) -> int:
        handle = self.open_files.get(fh)
        if handle is None:
            raise PosixError(errno.EBADF)
        if self.readonly or not handle.writable:
            raise self._reject("write", errno.EBADF if not handle.writable else errno.EROFS, path=handle.path)
        if offset < 0:
            raise PosixError(errno.EINVAL)
        st = self._stat_file_strict(handle.path, "write_stat")
        if st is None:
            raise PosixError(errno.ENOENT, handle.path)
        cur = self.vol.read_file(handle.path)
        if cur is None:
            raise PosixError(errno.ENOENT, handle.path)

        pos = len(cur) if handle.append else offset
        end = pos + len(buf)
        if end > layout.MAX_PAYLOAD_BYTES:
            raise self._reject(
                "write",
                errno.EFBIG,
                path=handle.path,
                requested_end=end,
                limit=layout.MAX_PAYLOAD_BYTES,
            )
        if pos > len(cur):
            # POSIX zero-filled hole between EOF and offset
            out = bytearray(cur)
            out.extend(bytes(pos - len(cur)))
            out.extend(buf)
        else:
            out = bytearray(max(len(cur), end))
            out[: len(cur)] = cur
            out[pos:end] = buf

        self.vol.write_file(handle.path, bytes(out), mode=st["mode"], uid=st["uid"], gid=st["gid"])
        return len(buf)

    def setattr(
        self,
        ino: int,
        *,
        size: int | None = None,
        mode: int | None = None,
        uid: int | None = None,
        gid: int | None = None,
        atime_ns: int | None = None,
        mtime_ns: int | None = None,
        ctime_ns: int | None = None,
        allow_implicit_times: bool = False,
    ) -> StatInfo:
        if self.readonly:
            raise self._reject("setattr", errno.EROFS, ino=ino)
        if ino in self.ino_to_dir:
            raise self._reject("setattr", errno.EOPNOTSUPP, ino=ino, reason="immutable declared directory")
        path = self.ino_to_path.get(ino)
        if path is None:
            raise PosixError(errno.ENOENT)

        # Never silently discard explicit timestamp updates unless combined with an accepted content/mode update
        # or explicitly refused!
        if (atime_ns is not None or mtime_ns is not None or ctime_ns is not None) and not allow_implicit_times:
            raise self._reject(
                "setattr",
                errno.EOPNOTSUPP,
                path=path,
                reason="v1 stable format does not store timestamps; explicit utimens/touch refused",
            )

        st = self._stat_file_strict(path, "setattr")
        if st is None:
            raise PosixError(errno.ENOENT, path)

        new_mode = st["mode"]
        new_uid = st["uid"]
        new_gid = st["gid"]

        if mode is not None:
            if mode & 0o7000:
                raise self._reject("setattr", errno.EOPNOTSUPP, path=path, mode=oct(mode), reason="special mode bits unsupported")
            new_mode = mode & 0o777
        if uid is not None:
            if uid < 0 or uid >= (1 << 32):
                raise self._reject("setattr", errno.EINVAL, path=path, uid=uid)
            new_uid = uid
        if gid is not None:
            if gid < 0 or gid >= (1 << 32):
                raise self._reject("setattr", errno.EINVAL, path=path, gid=gid)
            new_gid = gid

        if size is not None:
            if size < 0:
                raise PosixError(errno.EINVAL)
            if size > layout.MAX_PAYLOAD_BYTES:
                raise self._reject("truncate", errno.EFBIG, path=path, size=size, limit=layout.MAX_PAYLOAD_BYTES)
            if size == 0:
                new_data = b""
            else:
                cur = self.vol.read_file(path)
                if cur is None:
                    raise PosixError(errno.ENOENT, path)
                if size <= len(cur):
                    new_data = cur[:size]
                else:
                    new_data = cur + bytes(size - len(cur))
            self.vol.write_file(path, new_data, mode=new_mode, uid=new_uid, gid=new_gid)
        elif mode is not None or uid is not None or gid is not None:
            self.vol.chmod_chown(path, mode=new_mode, uid=new_uid, gid=new_gid)

        updated = self._stat_file_strict(path, "setattr_after")
        assert updated is not None
        return self._file_stat_from_dict(path, updated)

    def flush(self, fh: int) -> None:
        if fh not in self.open_files:
            raise PosixError(errno.EBADF)
        if not self.readonly and self._on_fsync is not None:
            self._on_fsync()

    def fsync(self, fh: int, datasync: bool = False) -> None:
        if fh not in self.open_files:
            raise PosixError(errno.EBADF)
        if not self.readonly and self._on_fsync is not None:
            self._on_fsync()

    def release(self, fh: int) -> None:
        handle = self.open_files.pop(fh, None)
        if handle is None:
            raise PosixError(errno.EBADF)
        cnt = self.ino_open_counts.get(handle.ino, 0)
        if cnt <= 1:
            self.ino_open_counts.pop(handle.ino, None)
        else:
            self.ino_open_counts[handle.ino] = cnt - 1

    def opendir(self, ino: int) -> OpenDirHandle:
        """Directory listing: ALWAYS reads ALL 1,023 slot metadata blocks immediately via list_files."""
        if ino not in self.ino_to_dir:
            raise PosixError(errno.ENOTDIR)
        dir_path = self.ino_to_dir[ino]
        prefix = f"{dir_path}/" if dir_path else ""
        # Mandatory full metadata block read through recorder even for partial readdir!
        all_files = self.vol.list_files(prefix)

        entries: list[tuple[str, StatInfo]] = []
        # Direct declared subdirectories
        for d in self.dir_paths:
            if not d:
                continue
            d_parent = d.rsplit("/", 1)[0] if "/" in d else ""
            if d_parent == dir_path:
                child_name = d.rsplit("/", 1)[-1]
                entries.append((child_name, self._dir_stat(self.dir_to_ino[d])))

        # Direct regular file children
        for fname in all_files:
            rel = fname[len(prefix) :] if prefix else fname
            if "/" in rel:
                continue
            st = self._stat_file_strict(fname, "opendir_stat")
            if st is not None:
                entries.append((rel, self._file_stat_from_dict(fname, st)))

        entries.sort(key=lambda pair: pair[0])
        dh_id = self._next_dh
        self._next_dh += 1
        dh = OpenDirHandle(dh=dh_id, ino=ino, path=dir_path, entries=entries)
        self.open_dirs[dh_id] = dh
        return dh

    def readdir(self, dh: int, start_id: int = 0) -> list[tuple[int, str, StatInfo]]:
        handle = self.open_dirs.get(dh)
        if handle is None:
            raise PosixError(errno.EBADF)
        out = []
        for idx in range(start_id, len(handle.entries)):
            name, st = handle.entries[idx]
            out.append((idx + 1, name, st))
        return out

    def releasedir(self, dh: int) -> None:
        if dh not in self.open_dirs:
            raise PosixError(errno.EBADF)
        del self.open_dirs[dh]

    def unlink(self, parent_ino: int, name: str) -> None:
        if self.readonly:
            raise self._reject("unlink", errno.EROFS, parent_ino=parent_ino, name=name)
        full = self._join(parent_ino, name)
        if full in self.dir_set:
            raise self._reject("unlink", errno.EISDIR, path=full)
        # Reject unsafe unlink while any handle is open on this inode!
        existing_ino = self.path_to_ino.get(full)
        if existing_ino is not None and self.ino_open_counts.get(existing_ino, 0) > 0:
            raise self._reject("unlink", errno.EBUSY, path=full, reason="cannot unlink while open handles exist")
        st = self._stat_file_strict(full, "unlink")
        if st is None:
            raise PosixError(errno.ENOENT, full)
        self.vol.delete_file(full)
        if existing_ino is not None:
            self.path_to_ino.pop(full, None)
            self.ino_to_path.pop(existing_ino, None)

    # ---- Explicitly refused unsupported POSIX operations ----

    def unsupported(self, op: str, err: int = errno.EOPNOTSUPP, **detail) -> PosixError:
        return self._reject(op, err, **detail)
