#!/usr/bin/env python3
"""Real Linux FUSE 3 daemon exposing a Tributary Disk v2 (tributary-ns-v2) volume.

Requires Linux with /dev/fuse, pyfuse3==3.4.0, and trio==0.27.0.
Never imported by offline verifiers (v2/verify.py, v2/m7_verify.py, etc.).

Default strict tracking options:
  - direct_io=True, keep_cache=False
  - enable_writeback_cache=False, enable_acl=False, supports_dot_lookup=False
  - entry_timeout=0.0, attr_timeout=0.0 (uncached positive & negative lookups and attrs)
  - serialized handler execution (min_tasks=1, max_tasks=1)
"""
import argparse
from collections import Counter
import errno
import json
import os
from pathlib import Path
import platform
import signal
import stat
import sys
import time

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import pyfuse3
import trio

from device import Refusal
from v2.branch import (
    atomic_write_json,
    load_manifest,
    prepare_branch_session,
    seal_branch_session,
    workspace_lock,
)
from v2.checker import verify_root
from v2.store import ChunkStore, PROFILE_V2, ROOT_DIR_ID, validate_component
from v2.volume import OpenHandleV2, V2Volume

FIXED_NS = 1_766_851_200_000_000_000  # deterministic timestamp (2025-12-27T16:00:00Z)
RENAME_NOREPLACE = 1


class V2FuseOperations(pyfuse3.Operations):
    enable_writeback_cache = False
    enable_acl = False
    supports_dot_lookup = False

    def __init__(
        self,
        vol: V2Volume,
        *,
        readonly: bool = False,
        direct_io: bool = True,
        keep_cache: bool = False,
        entry_timeout: float = 0.0,
        attr_timeout: float = 0.0,
    ):
        super().__init__()
        self.vol = vol
        self.readonly = readonly
        self.sync_failed = False
        self.direct_io = direct_io
        self.keep_cache = keep_cache
        self.entry_timeout = entry_timeout
        self.attr_timeout = attr_timeout

        self.callbacks: Counter = Counter()
        self.rejected_ops: list[dict] = []

        # Stable inode <-> v2 node_id mapping
        self._next_inode = pyfuse3.ROOT_INODE + 1
        self._id_to_ino: dict[str, int] = {ROOT_DIR_ID: pyfuse3.ROOT_INODE}
        self._ino_to_id: dict[int, str] = {pyfuse3.ROOT_INODE: ROOT_DIR_ID}

        # Open directory handle snapshots for stable readdir pagination
        self._next_dh = 1
        self._open_dirs: dict[int, tuple[str, list[tuple[str, str]]]] = {}

        # Pre-register existing nodes from base root
        for nid in sorted(vol.root["nodes"]):
            self._ino_for(nid)

    def _ino_for(self, nid: str) -> int:
        ino = self._id_to_ino.get(nid)
        if ino is None:
            ino = self._next_inode
            self._next_inode += 1
            self._id_to_ino[nid] = ino
            self._ino_to_id[ino] = nid
        return ino

    def _node_for_ino(self, ino: int) -> tuple[str, dict]:
        nid = self._ino_to_id.get(ino)
        if nid is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        if nid in self.vol.root["nodes"]:
            return nid, self.vol.root["nodes"][nid]
        if nid in self.vol._unlinked_open_nodes:
            return nid, self.vol._unlinked_open_nodes[nid]
        raise pyfuse3.FUSEError(errno.ENOENT)

    def _reject(self, op: str, detail: str, err: int):
        self.rejected_ops.append({"op": op, "detail": detail, "errno": err})
        raise pyfuse3.FUSEError(err)

    def _make_attr(self, nid: str, node: dict) -> pyfuse3.EntryAttributes:
        attr = pyfuse3.EntryAttributes()
        attr.st_ino = self._ino_for(nid)
        attr.generation = 1
        attr.entry_timeout = self.entry_timeout
        attr.attr_timeout = self.attr_timeout
        attr.st_uid = node["uid"]
        attr.st_gid = node["gid"]
        attr.st_blksize = self.vol.chunk_size
        attr.st_atime_ns = FIXED_NS
        attr.st_mtime_ns = FIXED_NS
        attr.st_ctime_ns = FIXED_NS
        if node["kind"] == "dir":
            attr.st_mode = stat.S_IFDIR | node["mode"]
            # POSIX nlink = 2 + count of immediate subdirectories
            sub_dirs = sum(
                1
                for cid in node["entries"].values()
                if cid in self.vol.root["nodes"] and self.vol.root["nodes"][cid]["kind"] == "dir"
            )
            attr.st_nlink = 2 + sub_dirs
            attr.st_size = 4096
            attr.st_blocks = 8
        else:
            attr.st_mode = stat.S_IFREG | node["mode"]
            attr.st_nlink = 0 if nid in self.vol._unlinked_open_nodes else 1
            attr.st_size = node["size"]
            attr.st_blocks = (node["size"] + 511) // 512
        return attr

    def _decode_name(self, name: bytes) -> str:
        try:
            s = name.decode("utf-8")
            validate_component(s)
            return s
        except (UnicodeDecodeError, Refusal) as exc:
            self._reject("name", repr(name), errno.EINVAL)

    # ---- FUSE 3 handlers ----

    async def statfs(self, ctx):
        self.callbacks["statfs"] += 1
        st = pyfuse3.StatvfsData()
        st.f_bsize = self.vol.chunk_size
        st.f_frsize = self.vol.chunk_size
        st.f_blocks = 1 << 20
        st.f_bfree = 1 << 19
        st.f_bavail = 1 << 19
        st.f_files = 1 << 20
        st.f_ffree = 1 << 19
        st.f_favail = 1 << 19
        st.f_namemax = 255
        return st

    async def lookup(self, parent_inode, name, ctx=None):
        self.callbacks["lookup"] += 1
        parent_id, parent = self._node_for_ino(parent_inode)
        if parent["kind"] != "dir":
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        uname = self._decode_name(name)
        self.vol._record_id_read(parent_id)
        self.vol._record_attr_read(parent_id)
        self.vol._record_name_read(parent_id, uname)
        cid = parent["entries"].get(uname)
        if cid is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        self.vol._record_id_read(cid)
        self.vol._record_attr_read(cid)
        return self._make_attr(cid, self.vol.root["nodes"][cid])

    async def getattr(self, inode, ctx=None):
        self.callbacks["getattr"] += 1
        nid, node = self._node_for_ino(inode)
        self.vol._record_id_read(nid)
        self.vol._record_attr_read(nid)
        return self._make_attr(nid, node)

    async def access(self, inode, mode, ctx):
        self.callbacks["access"] += 1
        nid, node = self._node_for_ino(inode)
        self.vol._record_id_read(nid)
        self.vol._record_attr_read(nid)
        if mode == os.F_OK:
            return True
        if ctx.uid == 0:
            # Root still requires at least one execute bit for X_OK on regular files
            if (mode & os.X_OK) and node["kind"] == "file" and (node["mode"] & 0o111) == 0:
                return False
            return True
        perms = node["mode"]
        if ctx.uid == node["uid"]:
            shift = 6
        elif ctx.gid == node["gid"]:
            shift = 3
        else:
            shift = 0
        bits = (perms >> shift) & 0o7
        if (mode & os.R_OK) and not (bits & 0o4):
            return False
        if (mode & os.W_OK) and not (bits & 0o2):
            return False
        if (mode & os.X_OK) and not (bits & 0o1):
            return False
        return True

    async def setattr(self, inode, attr, fields, fh, ctx):
        self.callbacks["setattr"] += 1
        if self.readonly:
            raise pyfuse3.FUSEError(errno.EROFS)
        nid, node = self._node_for_ino(inode)
        self.vol._record_id_read(nid)
        self.vol._record_attr_read(nid)

        if fields.update_mode:
            new_mode = stat.S_IMODE(attr.st_mode)
            if new_mode & 0o7000:
                self._reject("setattr.mode", oct(new_mode), errno.EPERM)
            node["mode"] = new_mode
            self.vol._record_attr_write(nid)
        if fields.update_uid:
            node["uid"] = attr.st_uid
            self.vol._record_attr_write(nid)
        if fields.update_gid:
            node["gid"] = attr.st_gid
            self.vol._record_attr_write(nid)
        if fields.update_size:
            if node["kind"] != "file":
                raise pyfuse3.FUSEError(errno.EISDIR)
            self.vol._truncate_node(node, attr.st_size)
        return self._make_attr(nid, node)

    async def opendir(self, inode, ctx):
        self.callbacks["opendir"] += 1
        nid, node = self._node_for_ino(inode)
        if node["kind"] != "dir":
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        self.vol._record_id_read(nid)
        self.vol._record_attr_read(nid)
        # Immediately record complete dir listing on opendir (even if caller only reads 1 page!)
        self.vol._record_dir_list(nid)
        snap = sorted(node["entries"].items())
        dh = self._next_dh
        self._next_dh += 1
        self._open_dirs[dh] = (nid, snap)
        return dh

    async def readdir(self, fh, start_id, token):
        self.callbacks["readdir"] += 1
        entry = self._open_dirs.get(fh)
        if entry is None:
            raise pyfuse3.FUSEError(errno.EBADF)
        dir_id, snap = entry
        self.vol._record_dir_list(dir_id)
        for idx in range(start_id, len(snap)):
            ename, cid = snap[idx]
            child = self.vol.root["nodes"].get(cid)
            if child is None:
                continue
            self.vol._record_id_read(cid)
            self.vol._record_attr_read(cid)
            attr = self._make_attr(cid, child)
            if not pyfuse3.readdir_reply(token, ename.encode("utf-8"), attr, idx + 1):
                break

    async def releasedir(self, fh):
        self.callbacks["releasedir"] += 1
        self._open_dirs.pop(fh, None)

    async def open(self, inode, flags, ctx):
        self.callbacks["open"] += 1
        nid, node = self._node_for_ino(inode)
        if node["kind"] != "file":
            raise pyfuse3.FUSEError(errno.EISDIR)
        acc = flags & os.O_ACCMODE
        writable = acc in (os.O_WRONLY, os.O_RDWR)
        if self.readonly and (writable or (flags & os.O_TRUNC) or (flags & os.O_APPEND)):
            raise pyfuse3.FUSEError(errno.EROFS)
        self.vol._record_id_read(nid)
        self.vol._record_attr_read(nid)
        if flags & os.O_TRUNC:
            self.vol._truncate_node(node, 0)
        fh = self.vol._next_fh
        self.vol._next_fh += 1
        self.vol.open_handles[fh] = OpenHandleV2(
            fh=fh,
            node_id=nid,
            writable=writable,
            append=bool(flags & os.O_APPEND),
        )
        return pyfuse3.FileInfo(fh=fh, direct_io=self.direct_io, keep_cache=self.keep_cache)

    async def create(self, parent_inode, name, mode, flags, ctx):
        self.callbacks["create"] += 1
        if self.readonly:
            raise pyfuse3.FUSEError(errno.EROFS)
        parent_id, parent = self._node_for_ino(parent_inode)
        if parent["kind"] != "dir":
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        uname = self._decode_name(name)
        fmode = stat.S_IMODE(mode)
        if fmode & 0o7000:
            self._reject("create.mode", oct(fmode), errno.EPERM)

        self.vol._record_id_read(parent_id)
        self.vol._record_attr_read(parent_id)
        self.vol._record_name_read(parent_id, uname)
        existing = parent["entries"].get(uname)
        if existing is not None:
            if flags & os.O_EXCL:
                raise pyfuse3.FUSEError(errno.EEXIST)
            node = self.vol.root["nodes"][existing]
            if node["kind"] != "file":
                raise pyfuse3.FUSEError(errno.EISDIR)
            self.vol._record_id_read(existing)
            self.vol._record_attr_read(existing)
            if flags & os.O_TRUNC:
                self.vol._truncate_node(node, 0)
            nid = existing
        else:
            nid = self.vol._new_id("f")
            from v2.store import EMPTY_SHA256
            node = {
                "id": nid,
                "kind": "file",
                "mode": fmode,
                "uid": ctx.uid,
                "gid": ctx.gid,
                "size": 0,
                "content_sha256": EMPTY_SHA256,
                "chunks": [],
            }
            self.vol.root["nodes"][nid] = node
            parent["entries"][uname] = nid
            self.vol._record_name_write(parent_id, uname)
            self.vol._record_dir_membership_write(parent_id)
            self.vol._record_id_write(nid)
            self.vol._record_content_write(nid)
            self.vol._record_attr_write(nid)

        fh = self.vol._next_fh
        self.vol._next_fh += 1
        acc = flags & os.O_ACCMODE
        self.vol.open_handles[fh] = OpenHandleV2(
            fh=fh,
            node_id=nid,
            writable=(acc in (os.O_WRONLY, os.O_RDWR) or existing is None),
            append=bool(flags & os.O_APPEND),
        )
        fi = pyfuse3.FileInfo(fh=fh, direct_io=self.direct_io, keep_cache=self.keep_cache)
        return (fi, self._make_attr(nid, node))

    async def read(self, fh, off, size):
        self.callbacks["read"] += 1
        h = self.vol.open_handles.get(fh)
        if h is None:
            raise pyfuse3.FUSEError(errno.EBADF)
        node = self.vol._get_active_node(h.node_id)
        return self.vol._read_node_at(node, off, size)

    async def write(self, fh, off, buf):
        self.callbacks["write"] += 1
        if self.readonly:
            raise pyfuse3.FUSEError(errno.EROFS)
        h = self.vol.open_handles.get(fh)
        if h is None or not h.writable:
            raise pyfuse3.FUSEError(errno.EBADF)
        node = self.vol._get_active_node(h.node_id)
        pos = node["size"] if h.append else off
        return self.vol._write_node_at(node, pos, buf)

    async def flush(self, fh):
        self.callbacks["flush"] += 1

    async def fsync(self, fh, datasync):
        self.callbacks["fsync"] += 1
        if self.readonly:
            return
        # Make the chunk references durable too. Never certify a still-open
        # session. This checkpoint is diagnostic only after interruption.
        try:
            root_sha = self.vol.store.put_root(self.vol.root)
            atomic_write_json(self.vol.store.root.parent / f"{self.vol.side}.staging.json", {
                "complete": False, "root_sha256": root_sha,
                "base_root_sha256": self.vol.base_root_sha,
                "accesses": self.vol.trace.to_dict(),
            })
        except (OSError, Refusal) as exc:
            self.sync_failed = True
            raise pyfuse3.FUSEError(getattr(exc, "errno", None) or errno.EIO) from exc

    async def release(self, fh):
        self.callbacks["release"] += 1
        if fh in self.vol.open_handles:
            self.vol.close_handle(fh)

    async def mkdir(self, parent_inode, name, mode, ctx):
        self.callbacks["mkdir"] += 1
        if self.readonly:
            raise pyfuse3.FUSEError(errno.EROFS)
        parent_id, parent = self._node_for_ino(parent_inode)
        if parent["kind"] != "dir":
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        uname = self._decode_name(name)
        dmode = stat.S_IMODE(mode)
        if dmode & 0o7000:
            self._reject("mkdir.mode", oct(dmode), errno.EPERM)

        self.vol._record_id_read(parent_id)
        self.vol._record_attr_read(parent_id)
        self.vol._record_name_read(parent_id, uname)
        if uname in parent["entries"]:
            raise pyfuse3.FUSEError(errno.EEXIST)
        nid = self.vol._new_id("d")
        node = {
            "id": nid,
            "kind": "dir",
            "mode": dmode,
            "uid": ctx.uid,
            "gid": ctx.gid,
            "entries": {},
        }
        self.vol.root["nodes"][nid] = node
        parent["entries"][uname] = nid
        self.vol._record_name_write(parent_id, uname)
        self.vol._record_attr_write(parent_id)  # st_nlink counts subdirectories
        self.vol._record_dir_membership_write(parent_id)
        self.vol._record_id_write(nid)
        self.vol._record_attr_write(nid)
        return self._make_attr(nid, node)

    async def rmdir(self, parent_inode, name, ctx):
        self.callbacks["rmdir"] += 1
        if self.readonly:
            raise pyfuse3.FUSEError(errno.EROFS)
        parent_id, parent = self._node_for_ino(parent_inode)
        if parent["kind"] != "dir":
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        uname = self._decode_name(name)
        self.vol._record_id_read(parent_id)
        self.vol._record_attr_read(parent_id)
        self.vol._record_name_read(parent_id, uname)
        cid = parent["entries"].get(uname)
        if cid is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        self.vol._record_id_read(cid)
        child = self.vol.root["nodes"][cid]
        if child["kind"] != "dir":
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        self.vol._record_dir_list(cid)
        if child["entries"]:
            raise pyfuse3.FUSEError(errno.ENOTEMPTY)
        del parent["entries"][uname]
        del self.vol.root["nodes"][cid]
        self.vol.root["tombstones"][cid] = {
            "id": cid,
            "kind": "dir",
            "last_parent": parent_id,
            "last_name": uname,
            "deleted_at_branch": self.vol.side,
        }
        self.vol._record_name_write(parent_id, uname)
        self.vol._record_attr_write(parent_id)  # st_nlink counts subdirectories
        self.vol._record_dir_membership_write(parent_id)
        self.vol._record_id_write(cid)

    async def unlink(self, parent_inode, name, ctx):
        self.callbacks["unlink"] += 1
        if self.readonly:
            raise pyfuse3.FUSEError(errno.EROFS)
        parent_id, parent = self._node_for_ino(parent_inode)
        if parent["kind"] != "dir":
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        uname = self._decode_name(name)
        self.vol._record_id_read(parent_id)
        self.vol._record_attr_read(parent_id)
        self.vol._record_name_read(parent_id, uname)
        cid = parent["entries"].get(uname)
        if cid is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        self.vol._record_id_read(cid)
        child = self.vol.root["nodes"][cid]
        if child["kind"] != "file":
            raise pyfuse3.FUSEError(errno.EISDIR)
        del parent["entries"][uname]
        if any(h.node_id == cid for h in self.vol.open_handles.values()):
            self.vol._unlinked_open_nodes[cid] = child
        del self.vol.root["nodes"][cid]
        self.vol.root["tombstones"][cid] = {
            "id": cid,
            "kind": "file",
            "last_parent": parent_id,
            "last_name": uname,
            "deleted_at_branch": self.vol.side,
        }
        self.vol._record_name_write(parent_id, uname)
        self.vol._record_dir_membership_write(parent_id)
        self.vol._record_id_write(cid)

    async def rename(self, parent_inode_old, name_old, parent_inode_new, name_new, flags, ctx):
        self.callbacks["rename"] += 1
        if self.readonly:
            raise pyfuse3.FUSEError(errno.EROFS)
        if flags not in (0, RENAME_NOREPLACE):
            self._reject("rename.flags", str(flags), errno.EINVAL)
        old_pid, old_p = self._node_for_ino(parent_inode_old)
        new_pid, new_p = self._node_for_ino(parent_inode_new)
        if old_p["kind"] != "dir" or new_p["kind"] != "dir":
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        old_n = self._decode_name(name_old)
        new_n = self._decode_name(name_new)

        self.vol._record_id_read(old_pid)
        self.vol._record_attr_read(old_pid)
        self.vol._record_name_read(old_pid, old_n)
        self.vol._record_id_read(new_pid)
        self.vol._record_attr_read(new_pid)
        self.vol._record_name_read(new_pid, new_n)

        src_id = old_p["entries"].get(old_n)
        if src_id is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        self.vol._record_id_read(src_id)
        src_node = self.vol.root["nodes"][src_id]

        if old_pid == new_pid and old_n == new_n:
            return

        if src_node["kind"] == "dir" and self.vol._is_ancestor(src_id, new_pid):
            raise pyfuse3.FUSEError(errno.EINVAL)

        dst_id = new_p["entries"].get(new_n)
        if dst_id is not None:
            if flags & RENAME_NOREPLACE:
                raise pyfuse3.FUSEError(errno.EEXIST)
            self.vol._record_id_read(dst_id)
            dst_node = self.vol.root["nodes"][dst_id]
            if src_node["kind"] == "dir" and dst_node["kind"] != "dir":
                raise pyfuse3.FUSEError(errno.ENOTDIR)
            if src_node["kind"] != "dir" and dst_node["kind"] == "dir":
                raise pyfuse3.FUSEError(errno.EISDIR)
            if dst_node["kind"] == "dir":
                self.vol._record_dir_list(dst_id)
                if dst_node["entries"]:
                    raise pyfuse3.FUSEError(errno.ENOTEMPTY)
            if any(h.node_id == dst_id for h in self.vol.open_handles.values()):
                self.vol._unlinked_open_nodes[dst_id] = dst_node
            del self.vol.root["nodes"][dst_id]
            self.vol.root["tombstones"][dst_id] = {
                "id": dst_id,
                "kind": dst_node["kind"],
                "last_parent": new_pid,
                "last_name": new_n,
                "deleted_at_branch": self.vol.side,
            }
            self.vol._record_id_write(dst_id)

        if src_node["kind"] == "dir":
            if old_pid != new_pid:
                self.vol._record_attr_write(old_pid)
                if dst_id is None:
                    self.vol._record_attr_write(new_pid)
            elif dst_id is not None:
                self.vol._record_attr_write(old_pid)
        del old_p["entries"][old_n]
        new_p["entries"][new_n] = src_id
        self.vol._record_name_write(old_pid, old_n)
        self.vol._record_name_write(new_pid, new_n)
        self.vol._record_dir_membership_write(old_pid)
        self.vol._record_dir_membership_write(new_pid)

    # ---- Explicitly unsupported ops ----

    async def link(self, inode, new_parent_inode, new_name, ctx):
        self.callbacks["link"] += 1
        self._reject("link", repr(new_name), errno.EOPNOTSUPP)

    async def symlink(self, parent_inode, name, target, ctx):
        self.callbacks["symlink"] += 1
        self._reject("symlink", f"{name!r}->{target!r}", errno.EOPNOTSUPP)

    async def mknod(self, parent_inode, name, mode, rdev, ctx):
        self.callbacks["mknod"] += 1
        self._reject("mknod", f"{name!r} mode={oct(mode)}", errno.EOPNOTSUPP)

    async def getxattr(self, inode, name, ctx):
        self.callbacks["getxattr"] += 1
        # Linux kernel probes security.capability on root writes; return ENODATA without poisoning writes
        if name in (b"security.capability", b"security.selinux", b"system.posix_acl_access", b"system.posix_acl_default"):
            raise pyfuse3.FUSEError(errno.ENODATA)
        self._reject("getxattr", repr(name), errno.EOPNOTSUPP)

    async def setxattr(self, inode, name, value, ctx):
        self.callbacks["setxattr"] += 1
        self._reject("setxattr", repr(name), errno.EOPNOTSUPP)

    async def listxattr(self, inode, ctx):
        self.callbacks["listxattr"] += 1
        self._reject("listxattr", str(inode), errno.EOPNOTSUPP)

    async def removexattr(self, inode, name, ctx):
        self.callbacks["removexattr"] += 1
        self._reject("removexattr", repr(name), errno.EOPNOTSUPP)


def mount_daemon(args) -> int:
    ws_dir = Path(args.workspace).resolve()
    mnt = Path(args.mountpoint).resolve()
    mnt.mkdir(parents=True, exist_ok=True)
    workload_flags = json.loads(args.workload_flags) if args.workload_flags else {}

    mount_config = {
        "kernel": platform.release(),
        "pyfuse3": getattr(pyfuse3, "__version__", "unknown"),
        "trio": getattr(trio, "__version__", "unknown"),
        "readonly": args.readonly,
        "direct_io": not args.no_direct_io,
        "keep_cache": args.keep_cache,
        "enable_writeback_cache": False,
        "enable_acl": False,
        "supports_dot_lookup": False,
        "entry_timeout": args.entry_timeout,
        "attr_timeout": args.attr_timeout,
        "quiescent_start": not args.non_quiescent,
        "default_permissions": not args.no_default_permissions,
    }

    with workspace_lock(ws_dir, exclusive=not args.readonly):
        manifest = load_manifest(ws_dir)
        store = ChunkStore(ws_dir / "store", chunk_size=manifest["chunk_size"], sync_chunks=True)

        if args.readonly:
            root_sha = args.root_sha or (ws_dir / "base_root.txt").read_text().strip()
            verify_root(store, root_sha, verify_chunk_bytes=True)
            vol = V2Volume(store, root_sha, side="ro", tracked=False)
        else:
            vol = prepare_branch_session(ws_dir, args.side, mount_config, workload_flags)

        ops = V2FuseOperations(
            vol,
            readonly=args.readonly,
            direct_io=mount_config["direct_io"],
            keep_cache=mount_config["keep_cache"],
            entry_timeout=mount_config["entry_timeout"],
            attr_timeout=mount_config["attr_timeout"],
        )

        fuse_opts = set(pyfuse3.default_options)
        if args.no_default_permissions:
            fuse_opts.discard("default_permissions")
        fuse_opts.add("fsname=tributary-v2")
        if args.readonly:
            fuse_opts.add("ro")
        if args.allow_other:
            fuse_opts.add("allow_other")

        pyfuse3.init(ops, str(mnt), fuse_opts)

        # Signal readiness file AFTER FUSE init succeeds
        if args.ready_file:
            rf = Path(args.ready_file)
            rf.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(
                rf,
                {
                    "pid": os.getpid(),
                    "mountpoint": str(mnt),
                    "side": args.side if not args.readonly else "ro",
                    "mount_config": mount_config,
                    "fuse_options": sorted(fuse_opts),
                },
            )

        interrupted = False

        def _handle_term(signum, frame):
            nonlocal interrupted
            interrupted = True
            pyfuse3.terminate()

        signal.signal(signal.SIGTERM, _handle_term)
        signal.signal(signal.SIGINT, _handle_term)

        try:
            trio.run(pyfuse3.main, 1, 1)
        finally:
            pyfuse3.close(unmount=True)

        if not args.readonly:
            if interrupted or ops.sync_failed:
                raise Refusal("interrupted or failed sync, leaving branch incomplete")
            receipt = seal_branch_session(
                ws_dir,
                args.side,
                vol,
                mount_config,
                workload_flags=workload_flags,
                callback_counts=dict(sorted(ops.callbacks.items())),
                rejected_ops=ops.rejected_ops,
            )
            if args.receipt_file:
                atomic_write_json(Path(args.receipt_file), receipt)
        else:
            if args.receipt_file:
                atomic_write_json(
                    Path(args.receipt_file),
                    {
                        "readonly": True,
                        "root_sha256": vol.base_root_sha,
                        "callback_counts": dict(sorted(ops.callbacks.items())),
                        "rejected_ops": ops.rejected_ops,
                    },
                )
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--mountpoint", required=True)
    ap.add_argument("--side", default="left", choices=("left", "right"))
    ap.add_argument("--readonly", action="store_true")
    ap.add_argument("--root-sha", default="")
    ap.add_argument("--ready-file", default="")
    ap.add_argument("--receipt-file", default="")
    ap.add_argument("--workload-flags", default="")
    ap.add_argument("--no-direct-io", action="store_true")
    ap.add_argument("--keep-cache", action="store_true")
    ap.add_argument("--entry-timeout", type=float, default=0.0)
    ap.add_argument("--attr-timeout", type=float, default=0.0)
    ap.add_argument("--non-quiescent", action="store_true")
    ap.add_argument("--no-default-permissions", action="store_true")
    ap.add_argument("--allow-other", action="store_true")
    return mount_daemon(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
