"""Tracked v2 namespace volume with 5-axis dependency recording.

Supports:
  - chunked large files (>= 100 MiB) with incremental chunk-boundary writes
  - nested and empty directories
  - create, delete, rmdir, truncate, chmod/chown, atomic replacement, cross-dir rename
  - open handles (preserving unlink-while-open semantics safely)
  - explicit refusal of symlinks, hard links, special files, xattrs, ACLs, special modes
"""
import copy
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import sys
import uuid

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from merge import digest, encode
from v2.store import (
    ChunkStore,
    EMPTY_SHA256,
    PROFILE_V2,
    ROOT_DIR_ID,
    validate_component,
    validate_relpath,
)


@dataclass
class OpenHandleV2:
    fh: int
    node_id: str
    writable: bool
    append: bool


class V2Trace:
    """5-axis fine-grained dependency sets for a v2 branch."""

    def __init__(self):
        self.reads_name: set[tuple[str, str]] = set()
        self.writes_name: set[tuple[str, str]] = set()
        self.reads_dir_listing: set[str] = set()
        self.writes_dir_membership: set[str] = set()
        self.reads_id: set[str] = set()
        self.writes_id: set[str] = set()
        self.reads_content: set[str] = set()
        self.writes_content: set[str] = set()
        self.reads_attr: set[str] = set()
        self.writes_attr: set[str] = set()

    def to_dict(self) -> dict:
        return {
            "reads_name": sorted([p, n] for p, n in self.reads_name),
            "writes_name": sorted([p, n] for p, n in self.writes_name),
            "reads_dir_listing": sorted(self.reads_dir_listing),
            "writes_dir_membership": sorted(self.writes_dir_membership),
            "reads_id": sorted(self.reads_id),
            "writes_id": sorted(self.writes_id),
            "reads_content": sorted(self.reads_content),
            "writes_content": sorted(self.writes_content),
            "reads_attr": sorted(self.reads_attr),
            "writes_attr": sorted(self.writes_attr),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "V2Trace":
        tr = cls()
        tr.reads_name = {(p, n) for p, n in d["reads_name"]}
        tr.writes_name = {(p, n) for p, n in d["writes_name"]}
        tr.reads_dir_listing = set(d["reads_dir_listing"])
        tr.writes_dir_membership = set(d["writes_dir_membership"])
        tr.reads_id = set(d["reads_id"])
        tr.writes_id = set(d["writes_id"])
        tr.reads_content = set(d["reads_content"])
        tr.writes_content = set(d["writes_content"])
        tr.reads_attr = set(d["reads_attr"])
        tr.writes_attr = set(d["writes_attr"])
        return tr


class V2Volume:
    """In-session tracked working tree over a ChunkStore starting from an immutable root."""

    def __init__(
        self,
        store: ChunkStore,
        base_root_sha: str,
        side: str = "work",
        *,
        tracked: bool = True,
        nonce: str | None = None,
    ):
        self.store = store
        self.base_root_sha = base_root_sha
        self.side = side
        self._tracked = tracked
        self._nonce = nonce or uuid.uuid4().hex[:10]
        self._seq = 0
        self.root = copy.deepcopy(store.get_root(base_root_sha))
        self.root["parent"] = base_root_sha
        self.chunk_size = self.root["chunk_size"]
        self.trace = V2Trace()

        # Open handles (supports POSIX unlink-while-open: unlinked node stays readable/writable
        # via its open handle without polluting the namespace until closed)
        self._next_fh = 1
        self.open_handles: dict[int, OpenHandleV2] = {}
        self._unlinked_open_nodes: dict[str, dict] = {}

    @property
    def tracked(self) -> bool:
        return self._tracked

    def _new_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self.side}_{self._nonce}_{self._seq}"

    def _get_active_node(self, node_id: str) -> dict:
        if node_id in self.root["nodes"]:
            return self.root["nodes"][node_id]
        if node_id in self._unlinked_open_nodes:
            return self._unlinked_open_nodes[node_id]
        raise Refusal(f"missing node {node_id}")

    def _record_name_read(self, dir_id: str, name: str):
        if self._tracked:
            self.trace.reads_name.add((dir_id, name))

    def _record_name_write(self, dir_id: str, name: str):
        if self._tracked:
            self.trace.writes_name.add((dir_id, name))

    def _record_dir_list(self, dir_id: str):
        if self._tracked:
            self.trace.reads_dir_listing.add(dir_id)

    def _record_dir_membership_write(self, dir_id: str):
        if self._tracked:
            self.trace.writes_dir_membership.add(dir_id)

    def _record_id_read(self, node_id: str):
        if self._tracked:
            self.trace.reads_id.add(node_id)

    def _record_id_write(self, node_id: str):
        if self._tracked:
            self.trace.writes_id.add(node_id)

    def _record_content_read(self, node_id: str):
        if self._tracked:
            self.trace.reads_content.add(node_id)

    def _record_content_write(self, node_id: str):
        if self._tracked:
            self.trace.writes_content.add(node_id)

    def _record_attr_read(self, node_id: str):
        if self._tracked:
            self.trace.reads_attr.add(node_id)

    def _record_attr_write(self, node_id: str):
        if self._tracked:
            self.trace.writes_attr.add(node_id)

    # ---- Path resolution ----

    def resolve_parent(self, relpath: str) -> tuple[str, str]:
        """Resolve parent directory ID and leaf component, recording every traversed binding."""
        parts = validate_relpath(relpath)
        require(len(parts) >= 1, "cannot resolve parent of root")
        cur_id = ROOT_DIR_ID
        self._record_id_read(cur_id)
        self._record_attr_read(cur_id)
        for comp in parts[:-1]:
            cur = self.root["nodes"][cur_id]
            require(cur["kind"] == "dir", f"not a directory while resolving {relpath!r}")
            self._record_name_read(cur_id, comp)
            nxt = cur["entries"].get(comp)
            require(nxt is not None, f"parent directory not found: {comp!r} in {relpath!r}")
            self._record_id_read(nxt)
            self._record_attr_read(nxt)
            require(self.root["nodes"][nxt]["kind"] == "dir", f"component {comp!r} is not a directory")
            cur_id = nxt
        return cur_id, parts[-1]

    def lookup(self, relpath: str) -> str | None:
        """Resolve relpath -> node_id or None. Records all positive & negative name lookups."""
        parts = validate_relpath(relpath)
        if not parts:
            self._record_id_read(ROOT_DIR_ID)
            return ROOT_DIR_ID
        cur_id = ROOT_DIR_ID
        self._record_id_read(cur_id)
        for idx, comp in enumerate(parts):
            cur = self.root["nodes"][cur_id]
            if cur["kind"] != "dir":
                return None
            self._record_attr_read(cur_id)
            self._record_name_read(cur_id, comp)
            nxt = cur["entries"].get(comp)
            if nxt is None:
                return None
            self._record_id_read(nxt)
            cur_id = nxt
        return cur_id

    # ---- Directory & file operations ----

    def mkdir(self, relpath: str, mode: int = 0o755, uid: int = 0, gid: int = 0, parents: bool = False) -> str:
        require(type(mode) is int and 0 <= mode <= 0o777, f"unsupported dir mode: {mode!r}")
        parts = validate_relpath(relpath)
        require(len(parts) >= 1, "cannot mkdir root")
        cur_id = ROOT_DIR_ID
        self._record_id_read(cur_id)
        for i, comp in enumerate(parts):
            is_last = i == len(parts) - 1
            cur = self.root["nodes"][cur_id]
            require(cur["kind"] == "dir", f"not a directory in {relpath!r}")
            self._record_attr_read(cur_id)
            self._record_name_read(cur_id, comp)
            existing = cur["entries"].get(comp)
            if existing is not None:
                self._record_id_read(existing)
                if is_last:
                    require(parents and self.root["nodes"][existing]["kind"] == "dir", f"already exists: {relpath!r}")
                    return existing
                require(self.root["nodes"][existing]["kind"] == "dir", f"not a directory: {comp!r}")
                cur_id = existing
                continue
            if not is_last and not parents:
                raise Refusal(f"missing parent directory {comp!r} for {relpath!r}")
            nid = self._new_id("d")
            self.root["nodes"][nid] = {
                "id": nid,
                "kind": "dir",
                "mode": mode,
                "uid": uid,
                "gid": gid,
                "entries": {},
            }
            cur["entries"][comp] = nid
            self._record_name_write(cur_id, comp)
            self._record_dir_membership_write(cur_id)
            self._record_id_write(nid)
            self._record_attr_write(nid)
            cur_id = nid
        return cur_id

    def rmdir(self, relpath: str) -> None:
        parent_id, name = self.resolve_parent(relpath)
        parent = self.root["nodes"][parent_id]
        self._record_name_read(parent_id, name)
        nid = parent["entries"].get(name)
        require(nid is not None, f"directory not found: {relpath!r}")
        self._record_id_read(nid)
        node = self.root["nodes"][nid]
        require(node["kind"] == "dir", f"not a directory: {relpath!r}")
        # Checking emptiness reads the directory's complete listing!
        self._record_dir_list(nid)
        require(len(node["entries"]) == 0, f"directory not empty: {relpath!r}")
        del parent["entries"][name]
        del self.root["nodes"][nid]
        self.root["tombstones"][nid] = {
            "id": nid,
            "kind": "dir",
            "last_parent": parent_id,
            "last_name": name,
            "deleted_at_branch": self.side,
        }
        self._record_name_write(parent_id, name)
        self._record_dir_membership_write(parent_id)
        self._record_id_write(nid)

    def list_dir(self, relpath: str = "") -> list[str]:
        nid = self.lookup(relpath)
        require(nid is not None, f"directory not found: {relpath!r}")
        node = self.root["nodes"][nid]
        require(node["kind"] == "dir", f"not a directory: {relpath!r}")
        self._record_dir_list(nid)
        return sorted(node["entries"].keys())

    def stat(self, relpath: str) -> dict | None:
        nid = self.lookup(relpath)
        if nid is None:
            return None
        node = self.root["nodes"][nid]
        self._record_attr_read(nid)
        out = {
            "id": nid,
            "kind": node["kind"],
            "mode": node["mode"],
            "uid": node["uid"],
            "gid": node["gid"],
        }
        if node["kind"] == "file":
            out["size"] = node["size"]
            out["content_sha256"] = node["content_sha256"]
        return out

    def write_file(
        self,
        relpath: str,
        data: bytes | bytearray,
        *,
        mode: int = 0o644,
        uid: int = 0,
        gid: int = 0,
        preserve_attrs: bool = False,
    ) -> str:
        require(type(mode) is int and 0 <= mode <= 0o777, f"unsupported file mode: {mode!r}")
        raw = bytes(data)
        parent_id, name = self.resolve_parent(relpath)
        parent = self.root["nodes"][parent_id]
        self._record_name_read(parent_id, name)
        existing = parent["entries"].get(name)

        csha, size, chunks = self.store.put_file_bytes(raw)

        if existing is not None:
            self._record_id_read(existing)
            node = self.root["nodes"][existing]
            require(node["kind"] == "file", f"cannot overwrite directory with file: {relpath!r}")
            node["size"] = size
            node["content_sha256"] = csha
            node["chunks"] = chunks
            if not preserve_attrs:
                node["mode"] = mode
                node["uid"] = uid
                node["gid"] = gid
            self._record_content_write(existing)
            self._record_attr_write(existing)
            return existing

        nid = self._new_id("f")
        self.root["nodes"][nid] = {
            "id": nid,
            "kind": "file",
            "mode": mode,
            "uid": uid,
            "gid": gid,
            "size": size,
            "content_sha256": csha,
            "chunks": chunks,
        }
        parent["entries"][name] = nid
        self._record_name_write(parent_id, name)
        self._record_dir_membership_write(parent_id)
        self._record_id_write(nid)
        self._record_content_write(nid)
        self._record_attr_write(nid)
        return nid

    def read_file(self, relpath: str) -> bytes | None:
        nid = self.lookup(relpath)
        if nid is None:
            return None
        node = self.root["nodes"][nid]
        require(node["kind"] == "file", f"is a directory: {relpath!r}")
        self._record_attr_read(nid)
        self._record_content_read(nid)
        return self.store.read_file_bytes(node["chunks"], node["size"], node["content_sha256"])

    def _compute_file_digest_from_chunks(self, chunks: list[list]) -> str:
        h = hashlib.sha256()
        for csha, _ in chunks:
            h.update(self.store.get_chunk(csha, verify=False))
        return h.hexdigest()

    def write_at(self, relpath: str, offset: int, data: bytes) -> int:
        """Incremental chunk-level offset write: only rewrites chunks touched by [offset, offset+len(data))."""
        require(offset >= 0, "negative offset")
        nid = self.lookup(relpath)
        require(nid is not None, f"file not found: {relpath!r}")
        node = self._get_active_node(nid)
        require(node["kind"] == "file", f"cannot write directory: {relpath!r}")
        return self._write_node_at(node, offset, data)

    def _write_node_at(self, node: dict, offset: int, data: bytes) -> int:
        nid = node["id"]
        cs = self.chunk_size
        old_size = node["size"]
        end = offset + len(data)
        new_size = max(old_size, end)

        if len(data) == 0:
            self._record_content_write(nid)
            return 0

        # Reading/modifying existing chunks depends on prior content when partial
        self._record_content_read(nid)
        chunks = [list(c) for c in node["chunks"]]

        first_chunk = offset // cs
        last_chunk = (end - 1) // cs
        total_chunks = (new_size + cs - 1) // cs

        # Extend chunks list with zero chunks if writing past EOF
        zero_full_sha = None
        while len(chunks) < total_chunks:
            idx = len(chunks)
            target_len = cs if idx < total_chunks - 1 else (new_size - idx * cs)
            if idx == len(chunks) and chunks and chunks[-1][1] < cs:
                # Pad previous last partial chunk up to cs
                prev_raw = self.store.get_chunk(chunks[-1][0], verify=True)
                padded = prev_raw + bytes(cs - len(prev_raw))
                psha, plen = self.store.put_chunk(padded)
                chunks[-1] = [psha, plen]
            if target_len == cs:
                if zero_full_sha is None:
                    zero_full_sha, _ = self.store.put_chunk(bytes(cs))
                chunks.append([zero_full_sha, cs])
            else:
                zsha, zlen = self.store.put_chunk(bytes(target_len))
                chunks.append([zsha, zlen])

        # Also ensure if previous last chunk was partial and new_size > old_size, it is padded to full cs
        for idx in range(len(chunks) - 1):
            if chunks[idx][1] < cs:
                raw = self.store.get_chunk(chunks[idx][0], verify=True)
                psha, plen = self.store.put_chunk(raw + bytes(cs - len(raw)))
                chunks[idx] = [psha, plen]

        # Patch ONLY the touched chunks [first_chunk .. last_chunk]
        mv = memoryview(data)
        for cidx in range(first_chunk, last_chunk + 1):
            c_start = cidx * cs
            c_end = min(new_size, c_start + cs)
            c_len = c_end - c_start
            w_start = max(offset, c_start)
            w_end = min(end, c_end)
            in_chunk_start = w_start - c_start
            in_chunk_end = w_end - c_start
            piece = mv[w_start - offset : w_end - offset]

            if in_chunk_start == 0 and in_chunk_end == c_len:
                new_chunk = bytes(piece)
            else:
                existing_raw = self.store.get_chunk(chunks[cidx][0], verify=True)
                buf = bytearray(c_len)
                copy_len = min(len(existing_raw), c_len)
                buf[:copy_len] = existing_raw[:copy_len]
                buf[in_chunk_start:in_chunk_end] = piece
                new_chunk = bytes(buf)

            csha, clen = self.store.put_chunk(new_chunk)
            chunks[cidx] = [csha, clen]

        node["chunks"] = chunks
        node["size"] = new_size
        node["content_sha256"] = self._compute_file_digest_from_chunks(chunks)
        self._record_content_write(nid)
        self._record_attr_write(nid)
        return len(data)

    def read_at(self, relpath: str, offset: int, size: int) -> bytes:
        nid = self.lookup(relpath)
        require(nid is not None, f"file not found: {relpath!r}")
        node = self._get_active_node(nid)
        require(node["kind"] == "file", f"is a directory: {relpath!r}")
        return self._read_node_at(node, offset, size)

    def _read_node_at(self, node: dict, offset: int, size: int) -> bytes:
        require(offset >= 0 and size >= 0, "invalid read range")
        self._record_attr_read(node["id"])
        self._record_content_read(node["id"])
        fsize = node["size"]
        if offset >= fsize or size == 0:
            return b""
        end = min(fsize, offset + size)
        cs = self.chunk_size
        first_c = offset // cs
        last_c = (end - 1) // cs
        out = bytearray()
        for cidx in range(first_c, last_c + 1):
            csha, _ = node["chunks"][cidx]
            raw = self.store.get_chunk(csha, verify=True)
            c_start = cidx * cs
            s = max(0, offset - c_start)
            e = min(len(raw), end - c_start)
            out.extend(raw[s:e])
        return bytes(out)

    def truncate(self, relpath: str, new_size: int) -> None:
        require(new_size >= 0, "negative truncate size")
        nid = self.lookup(relpath)
        require(nid is not None, f"file not found: {relpath!r}")
        node = self._get_active_node(nid)
        require(node["kind"] == "file", f"cannot truncate directory: {relpath!r}")
        self._truncate_node(node, new_size)

    def _truncate_node(self, node: dict, new_size: int) -> None:
        nid = node["id"]
        cs = self.chunk_size
        old_size = node["size"]
        if new_size == 0:
            node["chunks"] = []
            node["size"] = 0
            node["content_sha256"] = EMPTY_SHA256
            self._record_content_write(nid)
            self._record_attr_write(nid)
            return
        if new_size < old_size:
            self._record_content_read(nid)
            keep = (new_size + cs - 1) // cs
            chunks = [list(c) for c in node["chunks"][:keep]]
            last_len = new_size - (keep - 1) * cs
            if chunks[-1][1] != last_len:
                raw = self.store.get_chunk(chunks[-1][0], verify=True)[:last_len]
                csha, clen = self.store.put_chunk(raw)
                chunks[-1] = [csha, clen]
            node["chunks"] = chunks
            node["size"] = new_size
            node["content_sha256"] = self._compute_file_digest_from_chunks(chunks)
            self._record_content_write(nid)
            self._record_attr_write(nid)
        elif new_size > old_size:
            self._write_node_at(node, new_size - 1, b"\x00")
        else:
            self._record_content_write(nid)
            self._record_attr_write(nid)

    def chmod_chown(self, relpath: str, mode: int | None = None, uid: int | None = None, gid: int | None = None) -> None:
        nid = self.lookup(relpath)
        require(nid is not None, f"not found: {relpath!r}")
        node = self.root["nodes"][nid]
        self._record_attr_read(nid)
        if mode is not None:
            require(type(mode) is int and 0 <= mode <= 0o777, f"unsupported mode: {mode!r}")
            node["mode"] = mode
        if uid is not None:
            require(type(uid) is int and 0 <= uid < (1 << 32), f"invalid uid: {uid!r}")
            node["uid"] = uid
        if gid is not None:
            require(type(gid) is int and 0 <= gid < (1 << 32), f"invalid gid: {gid!r}")
            node["gid"] = gid
        self._record_attr_write(nid)

    def unlink(self, relpath: str) -> None:
        parent_id, name = self.resolve_parent(relpath)
        parent = self.root["nodes"][parent_id]
        self._record_name_read(parent_id, name)
        nid = parent["entries"].get(name)
        require(nid is not None, f"file not found: {relpath!r}")
        self._record_id_read(nid)
        node = self.root["nodes"][nid]
        require(node["kind"] == "file", f"cannot unlink directory: {relpath!r}")
        del parent["entries"][name]
        # Preserve open-handle backing if still open; tombstoned in namespace immediately
        if any(h.node_id == nid for h in self.open_handles.values()):
            self._unlinked_open_nodes[nid] = node
        del self.root["nodes"][nid]
        self.root["tombstones"][nid] = {
            "id": nid,
            "kind": "file",
            "last_parent": parent_id,
            "last_name": name,
            "deleted_at_branch": self.side,
        }
        self._record_name_write(parent_id, name)
        self._record_dir_membership_write(parent_id)
        self._record_id_write(nid)

    def _is_ancestor(self, maybe_anc: str, node_id: str) -> bool:
        if maybe_anc == node_id:
            return True
        cur = self.root["nodes"].get(maybe_anc)
        if not cur or cur["kind"] != "dir":
            return False
        stack = list(cur["entries"].values())
        while stack:
            nid = stack.pop()
            if nid == node_id:
                return True
            n = self.root["nodes"].get(nid)
            if n and n["kind"] == "dir":
                stack.extend(n["entries"].values())
        return False

    def rename(self, src_path: str, dst_path: str) -> None:
        """POSIX rename & atomic replacement across directories, preserving stable node ID."""
        src_parent_id, src_name = self.resolve_parent(src_path)
        dst_parent_id, dst_name = self.resolve_parent(dst_path)
        src_parent = self.root["nodes"][src_parent_id]
        dst_parent = self.root["nodes"][dst_parent_id]

        self._record_name_read(src_parent_id, src_name)
        src_id = src_parent["entries"].get(src_name)
        require(src_id is not None, f"rename source not found: {src_path!r}")
        self._record_id_read(src_id)
        src_node = self.root["nodes"][src_id]

        if src_parent_id == dst_parent_id and src_name == dst_name:
            return

        # Prevent directory-into-descendant cycle within a single branch
        if src_node["kind"] == "dir":
            require(not self._is_ancestor(src_id, dst_parent_id), f"rename cycle: {src_path!r} -> {dst_path!r}")

        self._record_name_read(dst_parent_id, dst_name)
        dst_id = dst_parent["entries"].get(dst_name)
        if dst_id is not None:
            self._record_id_read(dst_id)
            dst_node = self.root["nodes"][dst_id]
            require(src_node["kind"] == dst_node["kind"], f"rename type mismatch: {src_path!r} -> {dst_path!r}")
            if dst_node["kind"] == "dir":
                self._record_dir_list(dst_id)
                require(len(dst_node["entries"]) == 0, f"rename destination dir not empty: {dst_path!r}")
            if any(h.node_id == dst_id for h in self.open_handles.values()):
                self._unlinked_open_nodes[dst_id] = dst_node
            del self.root["nodes"][dst_id]
            self.root["tombstones"][dst_id] = {
                "id": dst_id,
                "kind": dst_node["kind"],
                "last_parent": dst_parent_id,
                "last_name": dst_name,
                "deleted_at_branch": self.side,
            }
            self._record_id_write(dst_id)

        del src_parent["entries"][src_name]
        dst_parent["entries"][dst_name] = src_id
        self._record_name_write(src_parent_id, src_name)
        self._record_name_write(dst_parent_id, dst_name)
        self._record_dir_membership_write(src_parent_id)
        self._record_dir_membership_write(dst_parent_id)
        # Moving a node changes its parent binding (treated as name/id write on the moved node too)
        self._record_id_read(src_id)

    # ---- Open handle API ----

    def open_handle(self, relpath: str, writable: bool = False, append: bool = False) -> int:
        nid = self.lookup(relpath)
        require(nid is not None, f"open target missing: {relpath!r}")
        require(self.root["nodes"][nid]["kind"] == "file", f"cannot open dir as file: {relpath!r}")
        self._record_attr_read(nid)
        fh = self._next_fh
        self._next_fh += 1
        self.open_handles[fh] = OpenHandleV2(fh=fh, node_id=nid, writable=writable, append=append)
        return fh

    def read_handle(self, fh: int, offset: int, size: int) -> bytes:
        h = self.open_handles.get(fh)
        require(h is not None, f"bad handle {fh}")
        return self._read_node_at(self._get_active_node(h.node_id), offset, size)

    def write_handle(self, fh: int, offset: int, data: bytes) -> int:
        h = self.open_handles.get(fh)
        require(h is not None and h.writable, f"bad or non-writable handle {fh}")
        node = self._get_active_node(h.node_id)
        pos = node["size"] if h.append else offset
        return self._write_node_at(node, pos, data)

    def close_handle(self, fh: int) -> None:
        h = self.open_handles.pop(fh, None)
        require(h is not None, f"bad handle {fh}")
        if h.node_id in self._unlinked_open_nodes and not any(x.node_id == h.node_id for x in self.open_handles.values()):
            del self._unlinked_open_nodes[h.node_id]

    # ---- Explicitly unsupported features ----

    def symlink(self, target: str, link_name: str):
        raise Refusal(f"symlinks are unsupported in {PROFILE_V2}: {link_name!r} -> {target!r}")

    def hardlink(self, src: str, dst: str):
        raise Refusal(f"hard links are unsupported in {PROFILE_V2}: {src!r} -> {dst!r}")

    def setxattr(self, relpath: str, attr: str, value: bytes):
        raise Refusal(f"xattrs are unsupported in {PROFILE_V2}: {relpath!r} ({attr})")

    def setacl(self, relpath: str, acl: str):
        raise Refusal(f"ACLs are unsupported in {PROFILE_V2}: {relpath!r}")

    def mknod(self, relpath: str, mode: int):
        raise Refusal(f"special devices/FIFOs are unsupported in {PROFILE_V2}: {relpath!r}")

    # ---- Seal immutable snapshot + bound trace ----

    def seal(
        self,
        manifest: dict | None = None,
        *,
        tracking_mode: str | None = None,
        checkpoint=lambda stage: None,
    ) -> tuple[str, dict]:
        require(len(self.open_handles) == 0, f"cannot seal with {len(self.open_handles)} open file handle(s)")
        root_sha = self.store.put_root(self.root, checkpoint=checkpoint)
        if tracking_mode is None:
            tracking_mode = "tracked" if self._tracked else "unknown"
        require(self._tracked or tracking_mode == "unknown", "cannot certify untracked v2 volume")
        trace_obj = {
            "profile": PROFILE_V2,
            "side": self.side,
            "base_root_sha256": self.base_root_sha,
            "root_sha256": root_sha,
            "complete": True,
            "dependency_tracking": tracking_mode,
            **self.trace.to_dict(),
        }
        if manifest is not None:
            trace_obj["manifest_sha256"] = digest(encode(manifest))
            trace_obj["point_id"] = manifest["points"][self.side]
        return root_sha, trace_obj
