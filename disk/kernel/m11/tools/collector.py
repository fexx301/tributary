"""M11.6 Resilient detached collector with interrupted-transfer resumption and chunk verification.

Supports two transport mechanisms:
1. Chunked serial stream (for small summaries & progress milestones, identical to M10.4).
2. Private resumable HTTP/SSH/file-chunked pull (for larger archives such as the 1,000-pair matrix
   or full benchmark raw samples, with per-chunk SHA-256, state persistence, and clean resumption
   after simulated or real network/process interruption).

Before any billable GCP run, `--selftest` simulates:
  - an interrupted transfer midway through chunks (partial state persisted on disk),
  - resumption from the persisted state fetching ONLY the remaining missing/corrupted chunks,
  - corrupted chunk detection & re-fetch,
  - missing chunk rejection,
  - reordered chunk assembly,
  - whole-archive SHA-256 verification and safe extraction,
  - credential hygiene check.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import sys
import tarfile
import tempfile
import time

CRED_RE = re.compile(
    r"BEGIN [A-Z ]*PRIVATE|VIRTAX_API_KEY|Bearer |\bsk-[A-Za-z0-9]{10}|AIza|ghp_|ya29\.",
    re.I,
)


def atomic_save(path: Path | str, data: bytes) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)
    fd = os.open(p.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def scan_credentials(text: str) -> list[str]:
    return [m.group(0) for m in CRED_RE.finditer(text)]


class ChunkedArchiveState:
    """On-disk resumable chunk receiver with per-chunk SHA-256 and whole-archive digest verification."""

    def __init__(self, state_dir: Path, tag: str = "M11"):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.tag = tag
        self.chunks_dir = self.state_dir / "chunks"
        self.chunks_dir.mkdir(exist_ok=True)
        self.meta_path = self.state_dir / "transfer_state.json"
        self.meta = self._load_meta()

    def _load_meta(self) -> dict:
        if self.meta_path.is_file():
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        return {
            "tag": self.tag,
            "total_chunks": None,
            "total_bytes": None,
            "archive_sha256": None,
            "chunk_digests": {},
            "corrupted_rejections": 0,
            "resume_count": 0,
        }

    def _persist(self) -> None:
        atomic_save(self.meta_path, (json.dumps(self.meta, indent=2, sort_keys=True) + "\n").encode())

    def register_manifest(self, total_chunks: int, total_bytes: int, archive_sha256: str) -> None:
        if self.meta["archive_sha256"] and self.meta["archive_sha256"] != archive_sha256:
            # New archive supersedes old partial state cleanly
            for p in self.chunks_dir.glob("chunk_*.bin"):
                p.unlink(missing_ok=True)
            self.meta["chunk_digests"] = {}
        self.meta["total_chunks"] = total_chunks
        self.meta["total_bytes"] = total_bytes
        self.meta["archive_sha256"] = archive_sha256
        self._persist()

    def accept_chunk(self, idx: int, raw: bytes, expected_sha: str) -> bool:
        """Verify chunk digest (16-hex prefix or full 64-hex SHA-256) and persist atomically."""
        actual = hashlib.sha256(raw).hexdigest()
        if len(expected_sha) == 16:
            ok = actual[:16] == expected_sha
        elif len(expected_sha) == 64:
            ok = actual == expected_sha
        else:
            ok = False
        if not ok:
            self.meta["corrupted_rejections"] = self.meta.get("corrupted_rejections", 0) + 1
            self._persist()
            return False
        chunk_file = self.chunks_dir / f"chunk_{idx:06d}.bin"
        atomic_save(chunk_file, raw)
        self.meta["chunk_digests"][str(idx)] = actual
        self._persist()
        return True

    def missing_indices(self) -> list[int]:
        total = self.meta.get("total_chunks")
        if total is None:
            return []
        missing = []
        for i in range(total):
            cf = self.chunks_dir / f"chunk_{i:06d}.bin"
            exp = self.meta["chunk_digests"].get(str(i))
            if not cf.is_file() or not exp:
                missing.append(i)
                continue
            if hashlib.sha256(cf.read_bytes()).hexdigest() != exp:
                cf.unlink(missing_ok=True)
                missing.append(i)
        return missing

    def is_complete(self) -> bool:
        total = self.meta.get("total_chunks")
        return total is not None and len(self.missing_indices()) == 0

    def reassemble(self, out_path: Path) -> str:
        """Reassemble all verified chunks into out_path and verify whole-archive SHA-256."""
        if not self.is_complete():
            raise ValueError(f"incomplete transfer: missing chunks {self.missing_indices()[:10]}")
        total = self.meta["total_chunks"]
        want_sha = self.meta["archive_sha256"]
        want_len = self.meta["total_bytes"]
        buf = bytearray()
        for i in range(total):
            raw = (self.chunks_dir / f"chunk_{i:06d}.bin").read_bytes()
            exp = self.meta["chunk_digests"][str(i)]
            if hashlib.sha256(raw).hexdigest() != exp:
                raise ValueError(f"chunk {i} altered on disk")
            buf.extend(raw)
        if len(buf) != want_len:
            raise ValueError(f"assembled byte length {len(buf)} != expected {want_len}")
        got_sha = hashlib.sha256(buf).hexdigest()
        if got_sha != want_sha:
            raise ValueError(f"whole-archive SHA-256 mismatch: {got_sha} != {want_sha}")
        atomic_save(out_path, bytes(buf))
        if hashlib.sha256(Path(out_path).read_bytes()).hexdigest() != want_sha:
            raise ValueError("post-write readback SHA-256 mismatch")
        return got_sha


def ingest_serial_stream(state: ChunkedArchiveState, serial_text: str, tag: str) -> bool:
    """Incrementally ingest chunked base64 serial lines into persistent ChunkedArchiveState.

    Line protocol:
      <TAG> startup
      <TAG>ART <idx> <sha16_of_b64> <b64_chunk>
      <TAG>END <total_chunks> <total_raw_bytes> <archive_sha256>
    """
    marker = f"{tag} startup"
    if marker in serial_text:
        serial_text = serial_text[serial_text.rfind(marker) :]
    ends = re.findall(re.escape(tag) + r"END (\d+) (\d+) ([0-9a-f]{64})", serial_text)
    if ends:
        total_chunks_s, total_raw_s, want_sha = ends[-1]
        state.register_manifest(int(total_chunks_s), int(total_raw_s), want_sha)

    existing = set(state.meta.get("chunk_digests", {}).keys())
    for idx_s, c_sha16, b64_chunk in re.findall(
        re.escape(tag) + r"ART (\d+) ([0-9a-f]{16}) ([A-Za-z0-9+/=]+)", serial_text
    ):
        if idx_s in existing:
            continue
        if hashlib.sha256(b64_chunk.encode()).hexdigest()[:16] != c_sha16:
            state.meta["corrupted_rejections"] = state.meta.get("corrupted_rejections", 0) + 1
            state._persist()
            continue
        raw = base64.b64decode(b64_chunk, validate=True)
        raw_sha = hashlib.sha256(raw).hexdigest()
        state.accept_chunk(int(idx_s), raw, raw_sha)
        existing.add(idx_s)
    return state.is_complete()


def safe_extract_tar_xz(archive_path: Path, dst_dir: Path) -> list[str]:
    """Extract a tar.xz archive safely (rejecting path traversal, symlinks escaping root, devices)."""
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    names = []
    with tarfile.open(archive_path, "r:xz") as tf:
        for m in tf.getmembers():
            if m.name.startswith("/") or ".." in Path(m.name).parts:
                raise ValueError(f"unsafe tar member path: {m.name!r}")
            if m.issym() or m.islnk() or m.isdev():
                raise ValueError(f"disallowed special tar member: {m.name!r}")
            names.append(m.name)
        tf.extractall(dst_dir)
    return names


def selftest_collector(out_dir: Path | None = None) -> dict:
    """M11.6 mandatory pre-billable-run collector selftest:
    Simulates an interrupted transfer, verifies disk-backed resumption fetching only missing chunks,
    verifies chunk checksum rejection + recovery, reordered chunks, whole-archive SHA-256,
    safe extraction, and credential hygiene.
    """
    tag = "M11TST"
    with tempfile.TemporaryDirectory(prefix="m11-collector-selftest-") as td:
        td_p = Path(td)
        ev = td_p / "evidence"
        ev.mkdir()
        (ev / "status.txt").write_text("m11 selftest ok\n", encoding="utf-8")
        (ev / "diagnostic.txt").write_text("simulated interrupted transfer diagnostic\n", encoding="utf-8")
        (ev / "payload.bin").write_bytes(os.urandom(32768))

        src_arc = td_p / "src.tar.xz"
        with tarfile.open(src_arc, "w:xz") as tf:
            tf.add(ev, arcname="evidence")
        raw = src_arc.read_bytes()
        want_sha = hashlib.sha256(raw).hexdigest()

        # Split raw bytes into deterministic 1024-byte chunks (raw binary chunks for resumable pull)
        chunk_sz = 1024
        chunks = [raw[i : i + chunk_sz] for i in range(0, len(raw), chunk_sz)]
        chunk_shas = [hashlib.sha256(c).hexdigest() for c in chunks]
        total = len(chunks)
        assert total >= 8, f"expected >= 8 chunks, got {total}"

        # --- Test 1: Interrupted binary chunk transfer + disk-persisted resumption ---
        st_dir = td_p / "resume_state"
        st1 = ChunkedArchiveState(st_dir, tag=tag)
        st1.register_manifest(total, len(raw), want_sha)

        # Transfer first half, corrupt chunk 3, then "crash" (drop st1)
        mid = total // 2
        for i in range(mid):
            if i == 3:
                corrupted = bytearray(chunks[i])
                corrupted[0] ^= 0xFF
                assert st1.accept_chunk(i, bytes(corrupted), chunk_shas[i]) is False
            else:
                assert st1.accept_chunk(i, chunks[i], chunk_shas[i]) is True
        assert not st1.is_complete()
        missing_after_interrupt = st1.missing_indices()
        assert 3 in missing_after_interrupt
        assert all(i in missing_after_interrupt for i in range(mid, total))
        assert all(i not in missing_after_interrupt for i in range(mid) if i != 3)

        # Resume in a brand new ChunkedArchiveState instance from disk!
        st2 = ChunkedArchiveState(st_dir, tag=tag)
        st2.meta["resume_count"] = st2.meta.get("resume_count", 0) + 1
        st2._persist()
        resumed_missing = st2.missing_indices()
        assert resumed_missing == missing_after_interrupt
        # Shuffle missing indices to prove out-of-order resumption works too
        shuffled_missing = list(resumed_missing)
        random.Random(20261228).shuffle(shuffled_missing)
        for i in shuffled_missing:
            assert st2.accept_chunk(i, chunks[i], chunk_shas[i]) is True
        assert st2.is_complete()
        assembled_path = td_p / "reassembled.tar.xz"
        got_sha = st2.reassemble(assembled_path)
        assert got_sha == want_sha
        assert assembled_path.read_bytes() == raw

        # --- Test 2: Serial chunk stream with interruption, reordering & corruption ---
        serial_lines = [f"{tag} startup"]
        for i, c in enumerate(chunks):
            b64 = base64.b64encode(c).decode()
            c_sha16 = hashlib.sha256(b64.encode()).hexdigest()[:16]
            serial_lines.append(f"{tag}ART {i} {c_sha16} {b64}")
        serial_lines.append(f"{tag}END {total} {len(raw)} {want_sha}")

        # First pass: truncated after mid chunks + corrupted chunk 1
        bad_line = serial_lines[2][:-2] + ("AA" if not serial_lines[2].endswith("AA") else "BB")
        partial_stream = "\n".join([serial_lines[0], serial_lines[1], bad_line, *serial_lines[3 : mid + 1]]) + "\n"
        s_state = ChunkedArchiveState(td_p / "serial_state", tag=tag)
        assert ingest_serial_stream(s_state, partial_stream, tag) is False

        # Second pass: reordered remaining lines + clean chunk 1 + END line
        rest = [serial_lines[2], *serial_lines[mid + 1 : -1]]
        random.Random(99).shuffle(rest)
        full_stream = partial_stream + "\n".join(rest) + "\n" + serial_lines[-1] + "\n"
        s_state_resumed = ChunkedArchiveState(td_p / "serial_state", tag=tag)
        assert ingest_serial_stream(s_state_resumed, full_stream, tag) is True
        serial_out = td_p / "serial_reassembled.tar.xz"
        assert s_state_resumed.reassemble(serial_out) == want_sha
        assert serial_out.read_bytes() == raw

        # --- Test 3: Safe extraction & credential hygiene ---
        ext = td_p / "extracted"
        members = safe_extract_tar_xz(assembled_path, ext)
        diag = (ext / "evidence" / "diagnostic.txt").read_text(encoding="utf-8")
        assert scan_credentials(diag) == []
        assert scan_credentials("leaked VIRTAX_API_KEY=abc") != []

    result = {
        "collector_selftest_passed": True,
        "tested_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "archive_bytes": len(raw),
        "total_chunks": total,
        "archive_sha256": want_sha,
        "interrupted_at_chunk": mid,
        "resumed_missing_count": len(missing_after_interrupt),
        "corrupted_chunk_rejected_and_recovered": True,
        "serial_stream_interrupted_and_reordered_ok": True,
        "safe_extract_members": len(members),
        "credential_hygiene_ok": True,
    }
    if out_dir is not None:
        out_p = Path(out_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        atomic_save(out_p / "collector-selftest.json", (json.dumps(result, indent=2) + "\n").encode())
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="M11.6 detached collector selftest & utilities")
    ap.add_argument("--selftest", action="store_true", help="Run interrupted-transfer & checksum selftest")
    ap.add_argument("--out", type=Path, default=None, help="Output directory for collector-selftest.json")
    args = ap.parse_args(argv)
    if args.selftest:
        res = selftest_collector(args.out)
        print(json.dumps(res, indent=2))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
