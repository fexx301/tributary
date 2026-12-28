"""Pure-Python read-only inspector for M10 64 MiB single-group ext4 root images.

Works on both Linux and macOS with Python 3.11+ stdlib only (zero mounts, zero e2fsprogs).
Independently parses the ext4 superblock, filesystem UUID, inode table, leaf extents, and
complete directory/file inventory including modes, UID/GID, sizes, and SHA-256 digests.
"""
import hashlib
from pathlib import Path
import struct
import uuid

IMAGE_SIZE = 64 << 20  # 67,108,864 bytes (16,384 x 4 KiB blocks, 1 block group)
BLOCK_SIZE = 4096


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Ext4Image:
    def __init__(self, raw: bytes):
        self.img = raw
        require(len(raw) == IMAGE_SIZE, f"expected {IMAGE_SIZE}-byte ext4 image, got {len(raw)}")
        sb = raw[1024:2048]

        def u32(off: int) -> int:
            return struct.unpack_from("<I", sb, off)[0]

        require(sb[56:58] == b"\x53\xef", "missing ext4 superblock magic 0xef53")
        require(u32(24) == 2, f"expected 4096-byte ext4 blocks (log_block_size=2), got {u32(24)}")
        state = struct.unpack_from("<H", sb, 58)[0]
        incompat = u32(96)
        require((state & 1) != 0 and (incompat & 4) == 0, "ext4 filesystem not clean or needs journal recovery")
        total_blocks = u32(4)
        blocks_per_group = u32(32)
        require(total_blocks == IMAGE_SIZE // BLOCK_SIZE and blocks_per_group >= total_blocks,
                f"expected single block group ({total_blocks} blocks), got bpg={blocks_per_group}")

        self.inodes_count = u32(0)
        self.stride = struct.unpack_from("<H", sb, 88)[0]
        require(self.stride in (128, 256, 512), f"unsupported inode size {self.stride}")
        self.fs_uuid = str(uuid.UUID(bytes=sb[104:120]))
        self.volume_name = sb[120:136].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        self.inode_table_off = BLOCK_SIZE * struct.unpack_from("<I", raw, BLOCK_SIZE + 8)[0]

        self.entries: dict[str, dict] = {}
        self._file_bytes: dict[str, bytes] = {}
        self._seen: set[int] = set()
        self._visit(2, "")

    def _visit(self, ino: int, path: str) -> None:
        require(1 <= ino <= self.inodes_count, f"inode out of range: {ino}")
        require(ino not in self._seen, f"duplicate link / cycle at inode {ino} ({path})")
        self._seen.add(ino)
        pos = self.inode_table_off + self.stride * (ino - 1)
        node = self.img[pos : pos + self.stride]

        mode, uid_lo, size_lo = struct.unpack_from("<HHI", node, 0)
        gid_lo = struct.unpack_from("<H", node, 24)[0]
        uid_hi = struct.unpack_from("<H", node, 120)[0]
        gid_hi = struct.unpack_from("<H", node, 122)[0]
        uid = uid_lo | (uid_hi << 16)
        gid = gid_lo | (gid_hi << 16)
        size_hi = struct.unpack_from("<I", node, 108)[0]
        require(size_hi == 0, f"unexpected >4GiB file on {path}")

        ftype = mode & 0xF000
        require(ftype in (0x4000, 0x8000), f"unsupported inode kind {hex(ftype)} at {path!r}")
        perm = mode & 0o7777

        # Parse ext4 extent tree (supports depth >= 0 and sparse zero-block holes from mkfs.ext4 -d)
        raw_data = self._read_extents(node[40:100], size_lo, path)

        if ftype == 0x4000:
            if path:
                self.entries[path] = {"kind": "dir", "uid": uid, "gid": gid, "mode": perm}
            i = 0
            while i < size_lo:
                child_ino, rec_len, name_len, _ = struct.unpack_from("<IHBB", raw_data, i)
                require(8 <= rec_len <= size_lo - i and rec_len % 4 == 0 and name_len <= rec_len - 8,
                        f"corrupt directory entry in {path!r}")
                if child_ino:
                    name = raw_data[i + 8 : i + 8 + name_len].decode("utf-8")
                    if name not in (".", ".."):
                        require(name and "/" not in name, f"invalid directory entry name {name!r}")
                        if name == "lost+found" and path == "":
                            pass
                        else:
                            child_path = f"{path}/{name}" if path else name
                            self._visit(child_ino, child_path)
                i += rec_len
        else:
            self.entries[path] = {
                "kind": "file",
                "uid": uid,
                "gid": gid,
                "mode": perm,
                "size": size_lo,
                "sha256": sha256_hex(raw_data),
            }
            self._file_bytes[path] = raw_data

    def _collect_leaf_extents(self, buf: bytes, path: str, out: list[tuple[int, int, int]]) -> None:
        magic, entries, max_entries, depth = struct.unpack_from("<4H", buf, 0)
        require(magic == 0xF30A and entries <= max_entries, f"corrupt extent header on {path!r}")
        require(12 + entries * 12 <= len(buf), f"extent entries exceed node buffer on {path!r}")
        if depth == 0:
            for j in range(entries):
                logical, length, start_hi, start_lo = struct.unpack_from("<IHHI", buf, 12 + 12 * j)
                require(0 < length <= 32768, f"unwritten/invalid extent length {length} on {path!r}")
                require(start_hi == 0 and start_lo + length <= (IMAGE_SIZE // BLOCK_SIZE), f"extent out of range on {path!r}")
                out.append((logical, length, start_lo))
        else:
            for j in range(entries):
                _blk, leaf_lo, leaf_hi, _unused = struct.unpack_from("<IIHH", buf, 12 + 12 * j)
                require(leaf_hi == 0 and 0 < leaf_lo < (IMAGE_SIZE // BLOCK_SIZE), f"extent index out of range on {path!r}")
                child = self.img[leaf_lo * BLOCK_SIZE : (leaf_lo + 1) * BLOCK_SIZE]
                self._collect_leaf_extents(child, path, out)

    def _read_extents(self, root_buf: bytes, size: int, path: str) -> bytes:
        leaves: list[tuple[int, int, int]] = []
        self._collect_leaf_extents(root_buf, path, leaves)
        data = bytearray(size)
        prev_end = 0
        for logical, length, start_lo in leaves:
            require(logical >= prev_end, f"overlapping or unsorted extents on {path!r}")
            prev_end = logical + length
            dst_off = logical * BLOCK_SIZE
            if dst_off >= size:
                break
            src_off = start_lo * BLOCK_SIZE
            copy_len = min(length * BLOCK_SIZE, size - dst_off)
            data[dst_off : dst_off + copy_len] = self.img[src_off : src_off + copy_len]
        return bytes(data)

    def read_file(self, path: str) -> bytes:
        require(path in self._file_bytes, f"file not found in ext4 image: {path!r}")
        return self._file_bytes[path]

    def summary(self) -> dict:
        return {
            "image_size": len(self.img),
            "image_sha256": sha256_hex(self.img),
            "fs_uuid": self.fs_uuid,
            "volume_name": self.volume_name,
            "file_count": sum(1 for e in self.entries.values() if e["kind"] == "file"),
            "dir_count": sum(1 for e in self.entries.values() if e["kind"] == "dir"),
            "inventory": dict(sorted(self.entries.items())),
        }


def inspect_ext4_file(path: Path) -> Ext4Image:
    return Ext4Image(Path(path).read_bytes())
