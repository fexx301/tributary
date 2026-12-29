"""Tracked block-level access layer for the experimental stable-slot format.

Records EVERY 4 KiB block read and written, including:
  - absent-name lookups (reads the target slot's metadata block)
  - reverted writes (written blocks remain in the write set)
  - deleted-slot history (recorded in both the slot tombstone and trace history)
  - directory enumeration (reads all 1,023 slot metadata blocks)

Refuses rename, hard links, symlinks, xattrs, ACLs, special files and slot collisions.
"""
import hashlib
import os
from pathlib import Path
import stat
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from merge import digest, encode, ranges
from stable.layout import (
    BLOCK_SIZE,
    EMPTY_SHA256,
    HEADER_BLOCKS,
    IMAGE_SIZE,
    MAX_PAYLOAD_BYTES,
    PAYLOAD_BLOCKS_PER_SLOT,
    SLOT_COUNT,
    STATE_ACTIVE,
    STATE_DELETED,
    ZERO_BLOCK,
    SlotCollision,
    decode_slot_meta,
    encode_slot_meta,
    slot_for_name,
    slot_meta_block,
    validate_header,
    validate_name,
)


def has_attrs(p):
    if hasattr(os, 'listxattr'):
        return bool(os.listxattr(p, follow_symlinks=False))
    if sys.platform == 'darwin':
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        n = libc.listxattr(os.fsencode(p), None, 0, 1)  # XATTR_NOFOLLOW
        if n < 0:
            raise Refusal(f'cannot read xattrs: {p.name}')
        if n:
            return True
        libc.acl_get_link_np.restype = ctypes.c_void_p
        acl = libc.acl_get_link_np(os.fsencode(p), 0x100) # ACL_TYPE_EXTENDED
        if acl:
            entry = ctypes.c_void_p()
            try:
                return libc.acl_get_entry(ctypes.c_void_p(acl), 0, ctypes.byref(entry)) == 0
            finally:
                libc.acl_free(ctypes.c_void_p(acl))
        if ctypes.get_errno() != 2:
            raise Refusal(f'cannot check ACL: {p.name}')
        return False
    raise Refusal('platform lacks attribute inspection')


class StableVolume:
    """Tracked interface over an in-memory bytearray or file-backed 64 MiB stable image."""

    def __init__(self, backing, tracked: bool = True, verify_header: bool = True):
        if isinstance(backing, (bytearray, memoryview)):
            require(len(backing) == IMAGE_SIZE, f"invalid volume size {len(backing)}")
            self._buf = backing
            self._file = None
        else:
            self._file = backing
            self._buf = None
            self._file.seek(0, os.SEEK_END)
            require(self._file.tell() == IMAGE_SIZE, "invalid file-backed volume size")
        self._tracked = tracked
        self.reads: set[int] = set()
        self.writes: set[int] = set()
        self.deleted_history: list[dict] = []
        if verify_header:
            validate_header(self._read_raw(0, HEADER_BLOCKS * BLOCK_SIZE))

    @property
    def tracked(self):
        return self._tracked

    def _read_raw(self, offset: int, length: int) -> bytes:
        if self._buf is not None:
            return bytes(self._buf[offset : offset + length])
        self._file.seek(offset)
        data = self._file.read(length)
        require(len(data) == length, "short read on volume")
        return data

    def _read_block(self, blk: int) -> bytes:
        require(0 <= blk < IMAGE_SIZE // BLOCK_SIZE, f"block out of range: {blk}")
        if self.tracked:
            self.reads.add(blk)
        return self._read_raw(blk * BLOCK_SIZE, BLOCK_SIZE)

    def _write_block(self, blk: int, data: bytes) -> None:
        require(len(data) == BLOCK_SIZE, "block write must be 4096 bytes")
        require(HEADER_BLOCKS <= blk < IMAGE_SIZE // BLOCK_SIZE, f"cannot write immutable or out-of-range block {blk}")
        if self.tracked:
            self.writes.add(blk)
        off = blk * BLOCK_SIZE
        if self._buf is not None:
            self._buf[off : off + BLOCK_SIZE] = data
        else:
            self._file.seek(off)
            require(self._file.write(data) == BLOCK_SIZE, "short write on volume")

    def read_file(self, name: str) -> bytes | None:
        """Read canonical file bytes, or None if absent. Always records metadata block read."""
        validate_name(name)
        s = slot_for_name(name)
        mblk = slot_meta_block(s)
        meta = decode_slot_meta(s, self._read_block(mblk))
        if meta is None or meta["state"] == STATE_DELETED:
            return None
        if meta["name"] != name:
            raise SlotCollision(f"slot {s} occupied by {meta['name']!r}, cannot read {name!r}")
        plen = meta["payload_len"]
        nblocks = (plen + BLOCK_SIZE - 1) // BLOCK_SIZE
        chunks = [self._read_block(mblk + 1 + i) for i in range(nblocks)]
        data = b"".join(chunks)[:plen]
        require(hashlib.sha256(data).digest() == meta["payload_sha256"],
                f"slot {s} ({name}): payload digest mismatch on read")
        return data

    def stat_file(self, name: str) -> dict | None:
        validate_name(name)
        s = slot_for_name(name)
        mblk = slot_meta_block(s)
        meta = decode_slot_meta(s, self._read_block(mblk))
        if meta is None or meta["state"] == STATE_DELETED:
            return None
        if meta["name"] != name:
            raise SlotCollision(f"slot {s} occupied by {meta['name']!r}, cannot stat {name!r}")
        return {
            "slot": s,
            "name": meta["name"],
            "mode": meta["mode"],
            "uid": meta["uid"],
            "gid": meta["gid"],
            "size": meta["payload_len"],
            "generation": meta["generation"],
            "payload_sha256": meta["payload_sha256"].hex(),
        }

    def write_file(
        self,
        name: str,
        data: bytes,
        mode: int = 0o644,
        uid: int = 0,
        gid: int = 0,
    ) -> dict:
        """Whole-file create or replacement in its deterministic owning slot."""
        validate_name(name)
        require(isinstance(data, (bytes, bytearray)), "payload must be bytes")
        data = bytes(data)
        require(len(data) <= MAX_PAYLOAD_BYTES, f"file {name!r} ({len(data)} bytes) exceeds {MAX_PAYLOAD_BYTES}")
        require(type(mode) is int and 0 <= mode <= 0o777, f"unsupported mode {mode!r}")
        s = slot_for_name(name)
        mblk = slot_meta_block(s)
        existing = decode_slot_meta(s, self._read_block(mblk))

        prev_blocks = 0
        prev_gen = 0
        if existing is not None:
            if existing["state"] == STATE_ACTIVE:
                if existing["name"] != name:
                    raise SlotCollision(
                        f"slot {s} collision: active file {existing['name']!r} blocks {name!r}"
                    )
                prev_blocks = (existing["payload_len"] + BLOCK_SIZE - 1) // BLOCK_SIZE
                prev_gen = existing["generation"]
            else:
                prev_gen = existing["generation"]

        new_gen = prev_gen + 1
        psha = hashlib.sha256(data).digest()
        new_blocks = (len(data) + BLOCK_SIZE - 1) // BLOCK_SIZE

        meta_block = encode_slot_meta(s, STATE_ACTIVE, name, mode, uid, gid, len(data), new_gen, psha)
        if existing is not None and existing["state"] == STATE_DELETED and existing["name"] != name:
            self.deleted_history.append(
                {"slot": s, "reused_from": existing["name"], "new_name": name, "generation": new_gen}
            )
        for i in range(new_blocks):
            chunk = data[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
            if len(chunk) < BLOCK_SIZE:
                chunk = chunk + bytes(BLOCK_SIZE - len(chunk))
            self._write_block(mblk + 1 + i, chunk)
        # Zero any trailing payload blocks previously occupied by a larger version
        for i in range(new_blocks, prev_blocks):
            self._write_block(mblk + 1 + i, ZERO_BLOCK)

        self._write_block(mblk, meta_block)
        return {"slot": s, "name": name, "size": len(data), "generation": new_gen, "payload_sha256": psha.hex()}

    def chmod_chown(self, name: str, mode: int | None = None, uid: int | None = None, gid: int | None = None) -> dict:
        validate_name(name)
        s = slot_for_name(name)
        mblk = slot_meta_block(s)
        existing = decode_slot_meta(s, self._read_block(mblk))
        require(existing is not None and existing["state"] == STATE_ACTIVE, f"file not found: {name!r}")
        if existing["name"] != name:
            raise SlotCollision(f"slot {s} occupied by {existing['name']!r}, cannot chmod {name!r}")
        new_mode = existing["mode"] if mode is None else mode
        new_uid = existing["uid"] if uid is None else uid
        new_gid = existing["gid"] if gid is None else gid
        new_gen = existing["generation"] + 1
        meta_block = encode_slot_meta(
            s,
            STATE_ACTIVE,
            name,
            new_mode,
            new_uid,
            new_gid,
            existing["payload_len"],
            new_gen,
            existing["payload_sha256"],
        )
        self._write_block(mblk, meta_block)
        return {"slot": s, "name": name, "mode": new_mode, "uid": new_uid, "gid": new_gid, "generation": new_gen}

    def delete_file(self, name: str) -> dict:
        validate_name(name)
        s = slot_for_name(name)
        mblk = slot_meta_block(s)
        existing = decode_slot_meta(s, self._read_block(mblk))
        require(existing is not None and existing["state"] == STATE_ACTIVE, f"file not found: {name!r}")
        if existing["name"] != name:
            raise SlotCollision(f"slot {s} occupied by {existing['name']!r}, cannot delete {name!r}")
        prev_blocks = (existing["payload_len"] + BLOCK_SIZE - 1) // BLOCK_SIZE
        new_gen = existing["generation"] + 1
        meta_block = encode_slot_meta(
            s,
            STATE_DELETED,
            name,
            0,
            0,
            0,
            0,
            new_gen,
            EMPTY_SHA256,
        )
        for i in range(prev_blocks):
            self._write_block(mblk + 1 + i, ZERO_BLOCK)
        self._write_block(mblk, meta_block)
        rec = {"slot": s, "name": name, "generation": new_gen, "action": "delete"}
        self.deleted_history.append(rec)
        return rec

    def list_files(self, prefix: str = "") -> list[str]:
        """Directory enumeration: reads ALL 1,023 slot metadata blocks."""
        if prefix:
            validate_name(prefix.rstrip("/"))
        found = []
        for s in range(SLOT_COUNT):
            mblk = slot_meta_block(s)
            meta = decode_slot_meta(s, self._read_block(mblk))
            if meta is not None and meta["state"] == STATE_ACTIVE:
                if not prefix or meta["name"].startswith(prefix):
                    found.append(meta["name"])
        return sorted(found)

    # Explicitly refuse unsupported POSIX features
    def rename(self, src: str, dst: str):
        raise Refusal(f"rename is unsupported in stable format v1: {src!r} -> {dst!r}")

    def hardlink(self, src: str, dst: str):
        raise Refusal(f"hard links are unsupported in stable format v1: {src!r} -> {dst!r}")

    def symlink(self, target: str, link_name: str):
        raise Refusal(f"symlinks are unsupported in stable format v1: {link_name!r} -> {target!r}")

    def setxattr(self, name: str, attr: str, value: bytes):
        raise Refusal(f"xattrs are unsupported in stable format v1: {name!r} ({attr})")

    def run_ops(self, ops: list[dict]) -> list:
        """Execute a sequence of structured operations against this tracked volume."""
        results = []
        for op in ops:
            require(type(op) is dict and type(op.get("op")) is str, "invalid operation record")
            kind = op["op"]
            if kind == "write":
                raw = op["data"]
                if type(raw) is str:
                    raw = raw.encode("utf-8")
                results.append(
                    self.write_file(
                        op["name"],
                        raw,
                        mode=op.get("mode", 0o644),
                        uid=op.get("uid", 0),
                        gid=op.get("gid", 0),
                    )
                )
            elif kind == "read":
                results.append(self.read_file(op["name"]))
            elif kind == "stat":
                results.append(self.stat_file(op["name"]))
            elif kind == "chmod":
                results.append(
                    self.chmod_chown(
                        op["name"],
                        mode=op.get("mode"),
                        uid=op.get("uid"),
                        gid=op.get("gid"),
                    )
                )
            elif kind == "delete":
                results.append(self.delete_file(op["name"]))
            elif kind == "list":
                results.append(self.list_files(op.get("prefix", "")))
            elif kind == "increment":
                # Read integer text file, increment by delta (default 1), write back
                cur = self.read_file(op["name"])
                require(cur is not None, f"increment target missing: {op['name']!r}")
                val = int(cur.decode("utf-8").strip()) + op.get("delta", 1)
                st = self.stat_file(op["name"])
                results.append(
                    self.write_file(op["name"], f"{val}\n".encode("utf-8"), mode=st["mode"], uid=st["uid"], gid=st["gid"])
                )
            elif kind == "off_duty":
                # Read peer's on-duty file; if peer == 1, clear own file to 0
                peer = self.read_file(op["peer"])
                if peer is not None and int(peer.decode("utf-8").strip()) != 0:
                    st = self.stat_file(op["name"])
                    results.append(
                        self.write_file(
                            op["name"],
                            b"0\n",
                            mode=st["mode"] if st else 0o644,
                            uid=st["uid"] if st else 0,
                            gid=st["gid"] if st else 0,
                        )
                    )
                else:
                    results.append(None)
            elif kind == "revert_raw":
                # Write a modification then restore the exact original bytes of the slot!
                name = op["name"]
                validate_name(name)
                s = slot_for_name(name)
                mblk = slot_meta_block(s)
                saved = [self._read_block(mblk + i) for i in range(1 + PAYLOAD_BLOCKS_PER_SLOT)]
                self.write_file(name, b"temporary-reverted-write")
                for i, blk_bytes in enumerate(saved):
                    self._write_block(mblk + i, blk_bytes)
                results.append({"reverted_slot": s, "name": name})
            elif kind == "rename":
                self.rename(op["src"], op["dst"])
            elif kind == "hardlink":
                self.hardlink(op["src"], op["dst"])
            elif kind == "symlink":
                self.symlink(op["target"], op["name"])
            elif kind == "setxattr":
                self.setxattr(op["name"], op["attr"], op.get("value", b""))
            else:
                raise Refusal(f"unsupported operation: {kind!r}")
        return results

    def build_trace(self, manifest: dict, side: str, image_bytes: bytes | bytearray, tracking_mode: str | None = None) -> dict:
        if tracking_mode is None:
            tracking_mode = "tracked" if self.tracked else "unknown"
        require(self.tracked or tracking_mode == "unknown", "cannot certify untracked accesses")
        return {
            "side": side,
            "manifest_sha256": digest(encode(manifest)),
            "base_sha256": manifest["base_sha256"],
            "point_id": manifest["points"][side],
            "image_sha256": digest(image_bytes),
            "complete": True,
            "dependency_tracking": tracking_mode,
            "reads": ranges(self.reads),
            "writes": ranges(self.writes),
            "deleted_history": list(self.deleted_history),
        }

    def export_dir(self, dst: Path) -> dict:
        """Materialize active files into an empty directory (host adapter helper)."""
        dst = Path(dst)
        require(not os.path.lexists(dst), f"destination exists: {dst}")
        dst.mkdir(parents=True, mode=0o755)
        exported = []
        for name in self.list_files():
            st = self.stat_file(name)
            data = self.read_file(name)
            target = dst / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as f:
                f.write(data)
            os.chmod(target, st["mode"])
            exported.append(name)
        return {"exported": exported, "count": len(exported)}

    def import_dir(self, src: Path) -> dict:
        """Import a directory of regular files into the volume (rejects links/special files)."""
        src = Path(src)
        require(stat.S_ISDIR(src.lstat().st_mode), f"directory required: {src}")
        require(not has_attrs(src), "source directory has xattrs or ACLs")
        imported = []
        for p in sorted(src.rglob("*")):
            st = p.lstat()
            require(not has_attrs(p), f"xattrs or ACLs unsupported: {p}")
            if stat.S_ISDIR(st.st_mode):
                continue
            require(stat.S_ISREG(st.st_mode), f"unsupported non-regular entry: {p}")
            require(st.st_nlink == 1, f"hard links unsupported: {p}")
            rel = p.relative_to(src).as_posix()
            mode = stat.S_IMODE(st.st_mode)
            require(not (mode & 0o7000), f"special mode unsupported: {rel}")
            self.write_file(rel, p.read_bytes(), mode=mode, uid=st.st_uid, gid=st.st_gid)
            imported.append(rel)
        return {"imported": imported, "count": len(imported)}
