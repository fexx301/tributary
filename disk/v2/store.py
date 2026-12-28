"""Content-addressed immutable chunk & root store for Tributary Disk v2 (tributary-ns-v2).

GC is intentionally disabled so all ancestors, snapshots, and staged candidates remain
immutable and intact across interruptions and out-of-space errors.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from merge import digest, encode, rename_new

FORMAT_NAME = "tributary-v2-root"
FORMAT_VERSION = 2
PROFILE_V2 = "tributary-ns-v2"
DEFAULT_CHUNK_SIZE = 256 << 10  # 256 KiB (400 chunks = 100 MiB)
ROOT_DIR_ID = "dir_root"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def validate_component(name: str) -> None:
    require(type(name) is str and 1 <= len(name.encode("utf-8")) <= 255, f"invalid entry name length: {name!r}")
    require("/" not in name and "\\" not in name and name not in (".", ".."), f"invalid entry name: {name!r}")
    for ch in name:
        c = ord(ch)
        require(c >= 0x20 and c != 0x7F, f"control char in entry name: {name!r}")


def validate_relpath(path: str) -> list[str]:
    require(type(path) is str, "path must be string")
    if path in ("", "."):
        return []
    require(not path.startswith("/") and not path.endswith("/") and "//" not in path, f"non-canonical path: {path!r}")
    parts = path.split("/")
    for part in parts:
        validate_component(part)
    return parts


class ChunkStore:
    """Immutable, append-only content-addressed chunk & root object store."""

    def __init__(self, root: Path, chunk_size: int = DEFAULT_CHUNK_SIZE, sync_chunks: bool = True):
        self.root = Path(root).resolve()
        self.chunk_size = chunk_size
        self.sync_chunks = sync_chunks
        self.chunks_dir = self.root / "chunks"
        self.roots_dir = self.root / "roots"
        self.chunks_dir.mkdir(parents=True, exist_ok=True)
        self.roots_dir.mkdir(parents=True, exist_ok=True)
        self.physical_bytes_written = 0
        self.chunks_written = 0
        self.chunks_deduplicated = 0

    def chunk_path(self, sha_hex: str) -> Path:
        require(type(sha_hex) is str and len(sha_hex) == 64, f"invalid chunk digest: {sha_hex!r}")
        return self.chunks_dir / sha_hex[:2] / sha_hex

    def has_chunk(self, sha_hex: str) -> bool:
        return self.chunk_path(sha_hex).is_file()

    def put_chunk(self, data: bytes | memoryview) -> tuple[str, int]:
        raw = bytes(data)
        require(len(raw) <= self.chunk_size, f"chunk length {len(raw)} exceeds {self.chunk_size}")
        sha_hex = digest(raw)
        dst = self.chunk_path(sha_hex)
        if dst.is_file():
            self.chunks_deduplicated += 1
            return sha_hex, len(raw)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if self.sync_chunks:
            _fsync_dir(self.chunks_dir)
        fd, tmp = tempfile.mkstemp(prefix=".chk-", dir=dst.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                n = f.write(raw)
                require(n == len(raw), "short chunk write")
                f.flush()
                if self.sync_chunks:
                    os.fsync(f.fileno())
            os.replace(tmp, dst)
            if self.sync_chunks:
                _fsync_dir(dst.parent)
            self.physical_bytes_written += len(raw)
            self.chunks_written += 1
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return sha_hex, len(raw)

    def get_chunk(self, sha_hex: str, verify: bool = True) -> bytes:
        p = self.chunk_path(sha_hex)
        require(p.is_file(), f"missing chunk: {sha_hex}")
        raw = p.read_bytes()
        if verify:
            require(digest(raw) == sha_hex, f"corrupt chunk digest: {sha_hex}")
        return raw

    def put_file_bytes(self, data: bytes | bytearray | memoryview) -> tuple[str, int, list[list]]:
        mv = memoryview(data)
        total = len(mv)
        hasher = hashlib.sha256()
        chunks: list[list] = []
        cs = self.chunk_size
        for pos in range(0, total, cs):
            piece = mv[pos : pos + cs]
            hasher.update(piece)
            csha, clen = self.put_chunk(piece)
            chunks.append([csha, clen])
        return hasher.hexdigest(), total, chunks

    def read_file_bytes(self, chunks: list[list], expected_size: int, expected_sha: str) -> bytes:
        parts = []
        got = 0
        hasher = hashlib.sha256()
        for csha, clen in chunks:
            raw = self.get_chunk(csha, verify=True)
            require(len(raw) == clen, f"chunk length mismatch for {csha}")
            parts.append(raw)
            hasher.update(raw)
            got += clen
        require(got == expected_size, f"file size mismatch: {got} != {expected_size}")
        require(hasher.hexdigest() == expected_sha, "file content digest mismatch")
        return b"".join(parts)

    def root_path(self, root_sha: str) -> Path:
        require(type(root_sha) is str and len(root_sha) == 64, f"invalid root digest: {root_sha!r}")
        return self.roots_dir / f"{root_sha}.json"

    def put_root(self, root_obj: dict, checkpoint=lambda stage: None) -> str:
        raw = encode(root_obj)
        root_sha = digest(raw)
        dst = self.root_path(root_sha)
        if dst.is_file():
            require(dst.read_bytes() == raw, f"root hash collision or corruption at {root_sha}")
            return root_sha
        fd, tmp = tempfile.mkstemp(prefix=".root-", dir=self.roots_dir)
        try:
            with os.fdopen(fd, "wb") as f:
                checkpoint("before_write")
                require(f.write(raw) == len(raw), "short root write")
                f.flush()
                checkpoint("before_fsync")
                os.fsync(f.fileno())
            checkpoint("before_publish")
            os.replace(tmp, dst)
            _fsync_dir(self.roots_dir)
            checkpoint("published")
            self.physical_bytes_written += len(raw)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return root_sha

    def get_root(self, root_sha: str) -> dict:
        p = self.root_path(root_sha)
        require(p.is_file(), f"missing root snapshot: {root_sha}")
        raw = p.read_bytes()
        require(digest(raw) == root_sha, f"corrupt root snapshot digest: {root_sha}")
        return json.loads(raw)

    def total_store_bytes(self) -> dict:
        chunk_bytes = 0
        chunk_count = 0
        for p in self.chunks_dir.rglob("*"):
            if p.is_file() and not p.name.startswith("."):
                chunk_bytes += p.stat().st_size
                chunk_count += 1
        root_bytes = 0
        root_count = 0
        for p in self.roots_dir.glob("*.json"):
            root_bytes += p.stat().st_size
            root_count += 1
        return {
            "chunk_files": chunk_count,
            "chunk_bytes": chunk_bytes,
            "root_files": root_count,
            "root_bytes": root_bytes,
            "total_bytes": chunk_bytes + root_bytes,
        }


def make_empty_root(chunk_size: int = DEFAULT_CHUNK_SIZE, uid: int = 0, gid: int = 0) -> dict:
    return {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "chunk_size": chunk_size,
        "parent": None,
        "root_dir_id": ROOT_DIR_ID,
        "nodes": {
            ROOT_DIR_ID: {
                "id": ROOT_DIR_ID,
                "kind": "dir",
                "mode": 0o755,
                "uid": uid,
                "gid": gid,
                "entries": {},
            }
        },
        "tombstones": {},
    }
