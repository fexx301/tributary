"""M11.2 Native Linux Branch Controller, Block I/O Tracer, and Three-Way Merger Orchestrator.

Runs inside disposable Linux 6.18.66 guests (QEMU/KVM or Virtax) to mount `tributary_stable`,
capture independent block-layer I/O via tracefs, freeze/drain/snapshot kernel bitmaps,
persist receipts atomically, and feed format-blind merges into unmodified `stable/combiner.py`.

All pure-data parsing helpers also run offline on macOS with zero kernel/FUSE dependencies.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import BLOCK, Refusal, require
from merge import digest, encode, load, ranges, read_file
from mounted.branch import atomic_install, check_dirs_against_catalog, normalize_declared_dirs
from stable import combiner, layout
from kernel.m11.tools.codec import (
    BITMAP_BYTES,
    build_native_receipt,
    bitmap_to_blocks,
    blocks_to_bitmap,
    make_diagnostic_block_io_trace,
    receipt_to_tracked_trace,
    validate_receipt,
)

# Exact Linux x86-64/arm64 ioctl numbers matching kernel/m11/fs/tributary_stable_uapi.h
_IOC_NRBITS = 8
_IOC_TYPEBITS = 8
_IOC_SIZEBITS = 14
_IOC_DIRBITS = 2
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS
_IOC_NONE = 0
_IOC_WRITE = 1
_IOC_READ = 2


def _IOC(direction: int, ioc_type: int, nr: int, size: int) -> int:
    return (
        (direction << _IOC_DIRSHIFT)
        | (ioc_type << _IOC_TYPESHIFT)
        | (nr << _IOC_NRSHIFT)
        | (size << _IOC_SIZESHIFT)
    )


TRIB_UAPI_MAGIC = 0x5452534E
TRIB_UAPI_VERSION = 1
TRIB_MODE_UNCACHED = 0
TRIB_MODE_CACHED = 1
TRIB_FLAG_FROZEN = 1 << 0
TRIB_FLAG_COVERAGE_VALID = 1 << 1
TRIB_FLAG_EPOCH_PREWARMED = 1 << 2
TRIB_FLAG_READONLY = 1 << 3
TRIB_FLAG_TEST_IO_ERR = 1 << 4

SNAPSHOT_STRUCT = struct.Struct("<IIII15Q64s2048s2048s")
assert SNAPSHOT_STRUCT.size == 4296

SEED_STRUCT = struct.Struct("<IIQ2048s2048s")
assert SEED_STRUCT.size == 4112

DELHIST_ENTRY_STRUCT = struct.Struct("<IIQ256s")
assert DELHIST_ENTRY_STRUCT.size == 272
TRIB_DELHIST_MAX = 32
DELHIST_BUF_SIZE = 8 + TRIB_DELHIST_MAX * DELHIST_ENTRY_STRUCT.size

TRIB_IOC_MAGIC = ord("T")
TRIB_IOC_FREEZE = _IOC(_IOC_NONE, TRIB_IOC_MAGIC, 1, 0)
TRIB_IOC_GET_SNAPSHOT = _IOC(_IOC_READ, TRIB_IOC_MAGIC, 2, SNAPSHOT_STRUCT.size)
TRIB_IOC_SEED_BITMAPS = _IOC(_IOC_WRITE, TRIB_IOC_MAGIC, 3, SEED_STRUCT.size)
TRIB_IOC_UNSAFE_RESET_EPOCH = _IOC(_IOC_NONE, TRIB_IOC_MAGIC, 4, 0)
TRIB_IOC_GET_DELHIST = _IOC(_IOC_READ, TRIB_IOC_MAGIC, 5, DELHIST_BUF_SIZE)
TRIB_IOC_INJECT_IO_ERR = _IOC(_IOC_NONE, TRIB_IOC_MAGIC, 6, 0)


def decode_snapshot(raw: bytes | bytearray) -> dict:
    require(len(raw) == SNAPSHOT_STRUCT.size, f"bad snapshot size {len(raw)}")
    fields = SNAPSHOT_STRUCT.unpack(raw)
    magic, version, mode_num, flags = fields[0:4]
    require(magic == TRIB_UAPI_MAGIC and version == TRIB_UAPI_VERSION, f"bad snapshot header {magic:#x} v{version}")
    (
        epoch_gen,
        io_errors,
        open_file_count,
        logical_reads,
        logical_writes,
        cache_page_hits,
        cache_page_misses,
        dcache_hits,
        dcache_neg_hits,
        dcache_misses,
        bdev_reads,
        bdev_writes,
        unsupported_ops,
        collisions,
        deleted_count,
    ) = fields[4:19]
    epoch_id_raw, read_bmp, write_bmp = fields[19:22]
    epoch_id = epoch_id_raw.split(b"\x00", 1)[0].decode("utf-8", "replace")
    return {
        "mode_num": mode_num,
        "recording_mode": "native_cached" if mode_num == TRIB_MODE_CACHED else "native_uncached",
        "frozen": bool(flags & TRIB_FLAG_FROZEN),
        "coverage_valid": bool(flags & TRIB_FLAG_COVERAGE_VALID),
        "epoch_prewarmed": bool(flags & TRIB_FLAG_EPOCH_PREWARMED),
        "readonly": bool(flags & TRIB_FLAG_READONLY),
        "test_io_err": bool(flags & TRIB_FLAG_TEST_IO_ERR),
        "epoch_id": epoch_id,
        "epoch_gen": epoch_gen,
        "io_errors": io_errors,
        "open_file_count": open_file_count,
        "reads": bitmap_to_blocks(read_bmp),
        "writes": bitmap_to_blocks(write_bmp),
        "read_bitmap_sha256": digest(read_bmp),
        "write_bitmap_sha256": digest(write_bmp),
        "telemetry": {
            "logical_reads": logical_reads,
            "logical_writes": logical_writes,
            "cache_page_hits": cache_page_hits,
            "cache_page_misses": cache_page_misses,
            "dcache_hits": dcache_hits,
            "dcache_neg_hits": dcache_neg_hits,
            "dcache_misses": dcache_misses,
            "bdev_reads": bdev_reads,
            "bdev_writes": bdev_writes,
            "unsupported_ops": unsupported_ops,
            "collisions": collisions,
            "deleted_count": deleted_count,
        },
    }


def decode_delhist(raw: bytes | bytearray) -> list[dict]:
    require(len(raw) == DELHIST_BUF_SIZE, f"bad delhist buf size {len(raw)}")
    magic, count = struct.unpack_from("<II", raw, 0)
    require(magic == TRIB_UAPI_MAGIC, f"bad delhist magic {magic:#x}")
    count = min(count, TRIB_DELHIST_MAX)
    out = []
    pos = 8
    for _ in range(count):
        slot, action, gen, name_raw = DELHIST_ENTRY_STRUCT.unpack_from(raw, pos)
        pos += DELHIST_ENTRY_STRUCT.size
        out.append(
            {
                "slot": slot,
                "action": "delete" if action == 1 else ("reuse" if action == 2 else f"code_{action}"),
                "generation": gen,
                "name": name_raw.split(b"\x00", 1)[0].decode("utf-8", "replace"),
            }
        )
    return out


# ---- Independent Linux tracefs block-layer I/O collector ----

TRACEFS_BLOCK_RE = re.compile(
    r"block_(?:bio_queue|rq_issue):\s+(\d+),(\d+)\s+([A-Z]+)\s+(?:\d+\s+\([^)]*\)\s+)?(\d+)\s+\+\s+(\d+)"
)


def parse_block_trace_lines(text: str, major: int, minor: int) -> dict:
    """Parse Linux tracefs block_bio_queue / block_rq_issue lines for exact (major, minor) into 4 KiB blocks."""
    read_blocks: set[int] = set()
    write_blocks: set[int] = set()
    read_events = 0
    write_events = 0
    read_bytes = 0
    write_bytes = 0
    for line in text.splitlines():
        m = TRACEFS_BLOCK_RE.search(line)
        if not m:
            continue
        maj, mn, rwbs, sector_s, nr_sec_s = int(m.group(1)), int(m.group(2)), m.group(3), int(m.group(4)), int(m.group(5))
        if maj != major or mn != minor:
            continue
        if nr_sec_s <= 0:
            continue
        start_byte = sector_s * 512
        end_byte = (sector_s + nr_sec_s) * 512
        start_blk = start_byte // BLOCK
        end_blk = min(layout.TOTAL_BLOCKS, (end_byte + BLOCK - 1) // BLOCK)
        if "W" in rwbs:
            write_events += 1
            write_bytes += nr_sec_s * 512
            write_blocks.update(range(start_blk, end_blk))
        elif "R" in rwbs:
            read_events += 1
            read_bytes += nr_sec_s * 512
            read_blocks.update(range(start_blk, end_blk))
    return {
        "major": major,
        "minor": minor,
        "read_blocks": read_blocks,
        "write_blocks": write_blocks,
        "read_events": read_events,
        "write_events": write_events,
        "read_bytes": read_bytes,
        "write_bytes": write_bytes,
    }


class BlockIOTracer:
    """Independent kernel tracefs block I/O recorder below the filesystem (Linux guest only)."""

    def __init__(self, dev_path: str):
        self.dev_path = dev_path
        st = os.stat(dev_path)
        self.major = os.major(st.st_rdev)
        self.minor = os.minor(st.st_rdev)
        self.trace_root = Path("/sys/kernel/tracing")
        self.available = False
        self.event_name = None
        self._raw_trace = ""

    def _ensure_tracefs(self) -> bool:
        if not (self.trace_root / "trace").exists():
            self.trace_root.mkdir(parents=True, exist_ok=True)
            subprocess.run(["mount", "-t", "tracefs", "tracefs", str(self.trace_root)], capture_output=True)
        return (self.trace_root / "trace").exists()

    def start(self) -> bool:
        if not self._ensure_tracefs():
            self.available = False
            return False
        # Prefer block_bio_queue (fires for both loop and virtio-blk!) or block_rq_issue
        for ev in ("block/block_bio_queue", "block/block_rq_issue"):
            ev_en = self.trace_root / "events" / ev / "enable"
            if ev_en.exists():
                self.event_name = ev
                break
        if not self.event_name:
            self.available = False
            return False
        (self.trace_root / "tracing_on").write_text("0\n")
        (self.trace_root / "trace").write_text("")
        # Disable other block events, enable chosen one
        for ev in ("block/block_bio_queue", "block/block_rq_issue"):
            p = self.trace_root / "events" / ev / "enable"
            if p.exists():
                p.write_text("1\n" if ev == self.event_name else "0\n")
        (self.trace_root / "buffer_size_kb").write_text("4096\n")
        (self.trace_root / "tracing_on").write_text("1\n")
        self.available = True
        return True

    def reset_window(self) -> None:
        """Clear accumulated trace buffer (e.g., right after prewarm in unsafe cached write-skew control)."""
        if not self.available:
            return
        (self.trace_root / "tracing_on").write_text("0\n")
        (self.trace_root / "trace").write_text("")
        (self.trace_root / "tracing_on").write_text("1\n")

    def stop(self) -> dict:
        if not self.available:
            return {
                "available": False,
                "major": self.major,
                "minor": self.minor,
                "read_blocks": set(),
                "write_blocks": set(),
                "read_events": 0,
                "write_events": 0,
                "read_bytes": 0,
                "write_bytes": 0,
            }
        (self.trace_root / "tracing_on").write_text("0\n")
        self._raw_trace = (self.trace_root / "trace").read_text(errors="replace")
        if self.event_name:
            p = self.trace_root / "events" / self.event_name / "enable"
            if p.exists():
                p.write_text("0\n")
        parsed = parse_block_trace_lines(self._raw_trace, self.major, self.minor)
        parsed["available"] = True
        parsed["event"] = self.event_name
        parsed["sample_lines"] = [
            ln.strip() for ln in self._raw_trace.splitlines()
            if ("block_bio_queue:" in ln or "block_rq_issue:" in ln)
        ][:10]
        return parsed


# ---- Loop device helpers (Linux guest only) ----

def attach_loop(img_path: Path) -> str:
    r = subprocess.run(["losetup", "--find", "--show", str(img_path)], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def detach_loop(dev_path: str) -> None:
    subprocess.run(["losetup", "-d", dev_path], capture_output=True, text=True)


def get_mountinfo_line(mountpoint: Path) -> str | None:
    mp = str(Path(mountpoint).resolve())
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        parts = line.split(" ")
        if len(parts) >= 5 and parts[4] == mp:
            return line
    return None


def ioctl_freeze(mountpoint: Path) -> None:
    fd = os.open(str(mountpoint), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.ioctl(fd, TRIB_IOC_FREEZE)
    finally:
        os.close(fd)


def ioctl_get_snapshot(mountpoint: Path) -> dict:
    fd = os.open(str(mountpoint), os.O_RDONLY | os.O_DIRECTORY)
    try:
        buf = bytearray(SNAPSHOT_STRUCT.size)
        fcntl.ioctl(fd, TRIB_IOC_GET_SNAPSHOT, buf, True)
        return decode_snapshot(buf)
    finally:
        os.close(fd)


def ioctl_seed_bitmaps(mountpoint: Path, reads: set[int], writes: set[int], prior_epoch_gen: int) -> None:
    payload = SEED_STRUCT.pack(
        TRIB_UAPI_MAGIC,
        TRIB_UAPI_VERSION,
        prior_epoch_gen,
        blocks_to_bitmap(reads),
        blocks_to_bitmap(writes),
    )
    fd = os.open(str(mountpoint), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.ioctl(fd, TRIB_IOC_SEED_BITMAPS, bytearray(payload), True)
    finally:
        os.close(fd)


def ioctl_unsafe_reset_epoch(mountpoint: Path) -> None:
    fd = os.open(str(mountpoint), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.ioctl(fd, TRIB_IOC_UNSAFE_RESET_EPOCH)
    finally:
        os.close(fd)


def ioctl_get_delhist(mountpoint: Path) -> list[dict]:
    fd = os.open(str(mountpoint), os.O_RDONLY | os.O_DIRECTORY)
    try:
        buf = bytearray(DELHIST_BUF_SIZE)
        fcntl.ioctl(fd, TRIB_IOC_GET_DELHIST, buf, True)
        return decode_delhist(buf)
    finally:
        os.close(fd)


def ioctl_inject_io_err(mountpoint: Path) -> None:
    fd = os.open(str(mountpoint), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.ioctl(fd, TRIB_IOC_INJECT_IO_ERR)
    finally:
        os.close(fd)


class NativeBranchSession:
    """Manages one M11.2 native Linux kernel filesystem epoch over a 64 MiB v1 block device or image file.

    Enforces:
      - Pre-mount incomplete receipt persisted and fsynced BEFORE mount becomes writable.
      - Monotonic carry-forward of prior sealed receipt on remount (or explicit refusal if corrupt/incomplete).
      - Freeze -> drain open handles -> snapshot bitmaps -> sync -> unmount -> reopen -> validate -> publish LAST.
      - Off-image receipt & diagnostic storage (never touches the 64 MiB data image).
    """

    def __init__(
        self,
        *,
        manifest: dict,
        side: str,
        image_path: Path | None = None,
        block_device: str | None = None,
        receipt_path: Path,
        mountpoint: Path,
        declared_dirs: list[str],
        mode: str = "uncached",
        readonly: bool = False,
        unsafe_allow_prewarm: bool = False,
        test_io_error: bool = False,
        validate_mode: str = "strict",
        trace_block_io: bool = True,
    ):
        require(side in ("left", "right"), f"bad side: {side!r}")
        require(mode in ("uncached", "cached"), f"bad mode: {mode!r}")
        require((image_path is None) != (block_device is None), "provide exactly one of image_path or block_device")
        self.manifest = manifest
        self.side = side
        self.image_path = Path(image_path) if image_path else None
        self.block_device = block_device
        self.receipt_path = Path(receipt_path)
        self.mountpoint = Path(mountpoint)
        self.declared_dirs = normalize_declared_dirs(declared_dirs)
        self.mode = mode
        self.recording_mode = "native_cached" if mode == "cached" else "native_uncached"
        self.readonly = readonly
        self.unsafe_allow_prewarm = unsafe_allow_prewarm
        self.test_io_error = test_io_error
        self.validate_mode = validate_mode
        self.trace_block_io = trace_block_io

        self.epoch_id = f"{side}-{uuid.uuid4().hex[:12]}"
        self._loop_dev: str | None = None
        self._active_dev: str | None = None
        self._tracer: BlockIOTracer | None = None
        self.prior_receipt: dict | None = None
        self.prior_reads: set[int] = set()
        self.prior_writes: set[int] = set()
        self.epoch_gen = 1
        self.mountinfo: str | None = None
        self.mounted = False

    def _read_raw_target(self) -> bytes:
        if self.image_path is not None:
            return read_file(self.image_path, expected=layout.IMAGE_SIZE)
        assert self.block_device is not None
        with open(self.block_device, "rb", buffering=0) as f:
            raw = f.read(layout.IMAGE_SIZE)
        require(len(raw) == layout.IMAGE_SIZE, f"short block device read: {len(raw)}")
        return raw

    def open(self) -> dict:
        combiner.manifest_ok(self.manifest)
        raw_before = self._read_raw_target()
        before_sha = digest(raw_before)
        cat = layout.validate_image(raw_before)
        check_dirs_against_catalog(self.declared_dirs, cat)

        prior_sha: str | None = None
        if self.receipt_path.exists():
            prior = load(self.receipt_path)
            p_reads, p_writes = validate_receipt(prior, self.manifest, self.side, expected_image_sha=before_sha)
            require(prior["complete"] is True, f"{self.side}: refusing resume from incomplete prior receipt")
            require(
                prior["coverage_valid"] is True and not prior["epoch_prewarmed"],
                f"{self.side}: refusing resume from invalid/prewarmed prior receipt",
            )
            require(prior["frozen"] is True and prior["io_errors"] == 0, f"{self.side}: prior receipt not cleanly sealed")
            self.prior_receipt = prior
            self.prior_reads = set(p_reads)
            self.prior_writes = set(p_writes)
            self.epoch_gen = prior["epoch_gen"] + 1
            prior_sha = digest(encode(prior))
        else:
            # Fresh branch must start from exact manifest base_sha256!
            require(before_sha == self.manifest["base_sha256"], f"{self.side}: initial branch image differs from base_sha256")
            self.epoch_gen = 1

        mount_policy = {
            "declared_dirs": self.declared_dirs,
            "readonly": self.readonly,
            "mode": self.mode,
            "validate": self.validate_mode,
            "unsafe_allow_prewarm": self.unsafe_allow_prewarm,
            "fs_type": "tributary_stable",
        }

        # CRITICAL M11.2 INVARIANT: Persist incomplete receipt BEFORE mounting writable!
        incomplete = build_native_receipt(
            manifest=self.manifest,
            side=self.side,
            epoch_id=self.epoch_id,
            epoch_gen=self.epoch_gen,
            image_sha256=before_sha,
            recording_mode=self.recording_mode,
            mount_policy=mount_policy,
            complete=False,
            coverage_valid=False,
            epoch_prewarmed=self.unsafe_allow_prewarm,
            frozen=False,
            io_errors=0,
            open_handles_at_freeze=0,
            reads=self.prior_reads,
            writes=self.prior_writes,
            prior_receipt_sha256=prior_sha,
            telemetry={"state": "mounted_incomplete"},
        )
        atomic_install(self.receipt_path, encode(incomplete), prefix=f".m11-inc-{self.side}-")

        self.mountpoint.mkdir(parents=True, exist_ok=True)
        if self.image_path is not None:
            self._loop_dev = attach_loop(self.image_path)
            self._active_dev = self._loop_dev
        else:
            self._active_dev = self.block_device

        assert self._active_dev is not None
        opts = [
            f"mode={self.mode}",
            f"epoch_id={self.epoch_id}",
            f"validate={self.validate_mode}",
        ]
        non_root_dirs = [d for d in self.declared_dirs if d]
        if non_root_dirs:
            opts.append("dirs=" + ":".join(non_root_dirs))
        if self.readonly:
            opts.append("ro")
        if self.unsafe_allow_prewarm:
            opts.append("unsafe_allow_prewarm=1")
        if self.test_io_error:
            opts.append("test_io_error=1")

        cmd = ["mount", "-t", "tributary_stable", "-o", ",".join(opts), self._active_dev, str(self.mountpoint)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            if self._loop_dev:
                detach_loop(self._loop_dev)
                self._loop_dev = None
            raise Refusal(f"native mount failed (rc={r.returncode}): {r.stderr.strip()}")
        self.mounted = True

        self.mountinfo = get_mountinfo_line(self.mountpoint)
        require(
            self.mountinfo is not None and " - tributary_stable " in self.mountinfo,
            f"mountinfo did not confirm native tributary_stable: {self.mountinfo!r}",
        )

        # Carry forward prior bitmaps into kernel monotonically if resuming a sealed branch
        try:
            if self.prior_receipt is not None:
                ioctl_seed_bitmaps(self.mountpoint, self.prior_reads, self.prior_writes, self.prior_receipt["epoch_gen"])

            # Start independent block I/O tracer AFTER mount validation so mount-time reads don't pollute workload trace
            if self.trace_block_io:
                self._tracer = BlockIOTracer(self._active_dev)
                self._tracer.start()
        except Exception:
            self.abort_unmount()
            raise

        return {
            "epoch_id": self.epoch_id,
            "epoch_gen": self.epoch_gen,
            "device": self._active_dev,
            "mountpoint": str(self.mountpoint),
            "mountinfo": self.mountinfo,
            "mode": self.mode,
            "prior_receipt_sha256": prior_sha,
        }

    def reset_unsafe_prewarm_window(self) -> None:
        """ONLY for the M11.3 deliberately unsafe cached write-skew negative control."""
        require(self.unsafe_allow_prewarm, "unsafe_allow_prewarm not enabled")
        ioctl_unsafe_reset_epoch(self.mountpoint)
        if self._tracer:
            self._tracer.reset_window()

    def seal(self, *, fail_before_publish: bool = False) -> dict:
        """M11.2 complete seal sequence: freeze -> snapshot -> unmount -> reopen -> validate -> publish LAST."""
        require(self.mounted, "session not mounted")
        t0 = time.monotonic()
        try:
            ioctl_freeze(self.mountpoint)
            snap = ioctl_get_snapshot(self.mountpoint)
            delhist = ioctl_get_delhist(self.mountpoint)
        except OSError as e:
            self.abort_unmount()
            raise Refusal(f"freeze/snapshot failed: {os.strerror(e.errno or 0)} ({e})") from None

        u = subprocess.run(["umount", str(self.mountpoint)], capture_output=True, text=True)
        self.mounted = False
        block_io = self._tracer.stop() if self._tracer else {"available": False, "read_blocks": set(), "write_blocks": set()}
        if self._loop_dev:
            detach_loop(self._loop_dev)
            self._loop_dev = None

        if u.returncode != 0:
            raise Refusal(f"umount failed (rc={u.returncode}): {u.stderr.strip()}")

        # Reopen raw image independently and validate EVERY byte with unmodified Python layout validator!
        raw_after = self._read_raw_target()
        after_sha = digest(raw_after)
        cat = layout.validate_image(raw_after)
        check_dirs_against_catalog(self.declared_dirs, cat)

        # Monotonic union with prior sealed sets (defense in depth!)
        final_reads = snap["reads"] | self.prior_reads
        final_writes = snap["writes"] | self.prior_writes

        prior_sha = digest(encode(self.prior_receipt)) if self.prior_receipt is not None else None
        mount_policy = {
            "declared_dirs": self.declared_dirs,
            "readonly": self.readonly,
            "mode": self.mode,
            "validate": self.validate_mode,
            "unsafe_allow_prewarm": self.unsafe_allow_prewarm,
            "fs_type": "tributary_stable",
            "mountinfo": self.mountinfo,
        }

        seal_ms = round((time.monotonic() - t0) * 1000.0, 3)
        telemetry = dict(snap["telemetry"])
        telemetry["seal_ms"] = seal_ms
        telemetry["block_io_available"] = bool(block_io.get("available"))
        telemetry["block_io_read_blocks"] = len(block_io.get("read_blocks", set()))
        telemetry["block_io_write_blocks"] = len(block_io.get("write_blocks", set()))
        telemetry["block_io_read_bytes"] = int(block_io.get("read_bytes", 0))
        telemetry["block_io_write_bytes"] = int(block_io.get("write_bytes", 0))

        if fail_before_publish:
            # Simulated crash right before publishing final complete receipt!
            raise Refusal("simulated interruption before publishing final receipt")

        final_receipt = build_native_receipt(
            manifest=self.manifest,
            side=self.side,
            epoch_id=self.epoch_id,
            epoch_gen=self.epoch_gen,
            image_sha256=after_sha,
            recording_mode=snap["recording_mode"],
            mount_policy=mount_policy,
            complete=True,
            coverage_valid=bool(snap["coverage_valid"] and snap["io_errors"] == 0 and snap["open_file_count"] == 0),
            epoch_prewarmed=bool(snap["epoch_prewarmed"]),
            frozen=bool(snap["frozen"]),
            io_errors=int(snap["io_errors"]),
            open_handles_at_freeze=int(snap["open_file_count"]),
            reads=final_reads,
            writes=final_writes,
            prior_receipt_sha256=prior_sha,
            telemetry=telemetry,
        )
        # Publish completion LAST!
        atomic_install(self.receipt_path, encode(final_receipt), prefix=f".m11-seal-{self.side}-")

        return {
            "receipt": final_receipt,
            "image_sha256": after_sha,
            "deleted_history_diagnostic": delhist,
            "block_io": {
                "available": bool(block_io.get("available")),
                "event": block_io.get("event"),
                "read_ranges": ranges(block_io.get("read_blocks", set())),
                "write_ranges": ranges(block_io.get("write_blocks", set())),
                "read_events": int(block_io.get("read_events", 0)),
                "write_events": int(block_io.get("write_events", 0)),
                "read_bytes": int(block_io.get("read_bytes", 0)),
                "write_bytes": int(block_io.get("write_bytes", 0)),
            },
            "mountinfo": self.mountinfo,
            "seal_ms": seal_ms,
        }

    def abort_unmount(self) -> None:
        if self._tracer:
            try:
                self._tracer.stop()
            except Exception:
                pass
        if self.mounted:
            subprocess.run(["umount", "-l", str(self.mountpoint)], capture_output=True)
            self.mounted = False
        if self._loop_dev:
            detach_loop(self._loop_dev)
            self._loop_dev = None


def run_three_comparisons(
    base_bytes: bytes | bytearray,
    left_bytes: bytes | bytearray,
    right_bytes: bytes | bytearray,
    manifest: dict,
    left_receipt: dict,
    right_receipt: dict,
    left_block_io: dict | None = None,
    right_block_io: dict | None = None,
) -> dict:
    """M11.3: Run all three decision comparisons on the exact same branch pair.

    1. image_diff_only (negative control — never promoted!)
    2. block_io_below_fs (diagnostic comparison — raw block I/O observed below guest FS)
    3. native_tracked (candidate — unmodified stable/combiner.py over validated native receipts)
    """
    out: dict = {}

    # 1. Final image differences alone (negative control)
    diff_rep: dict = {}
    changes = combiner.fast_scan(base_bytes, left_bytes, right_bytes, diff_rep)
    overlap = changes[0] & changes[1]
    imm = combiner.expand_ranges(manifest["immutable_blocks"], layout.TOTAL_BLOCKS, "immutable_blocks")
    if overlap or ((changes[0] | changes[1]) & imm):
        out["image_diff_only"] = {
            "verdict": "refused",
            "would_admit": False,
            "reason": f"block diff overlap ({len(overlap)} blocks)",
            "changed_blocks": diff_rep["changed_blocks"],
        }
    else:
        spliced = bytearray(base_bytes)
        for branch, dirty in ((left_bytes, changes[0]), (right_bytes, changes[1])):
            for blk in dirty:
                spliced[blk * BLOCK : (blk + 1) * BLOCK] = branch[blk * BLOCK : (blk + 1) * BLOCK]
        out["image_diff_only"] = {
            "verdict": "admitted_negative_control",
            "would_admit": True,
            "output_sha256": digest(spliced),
            "changed_blocks": diff_rep["changed_blocks"],
        }

    # 2. Block I/O observed below the guest filesystem
    if left_block_io and right_block_io and left_block_io.get("available") and right_block_io.get("available"):
        # 2a. Honest decision: coverage is unknown because block layer cannot observe cache hits -> MUST REFUSE!
        honest_rep: dict = {}
        try:
            honest_traces = {
                "left": make_diagnostic_block_io_trace(
                    manifest, "left", digest(left_bytes),
                    combiner.expand_ranges(left_block_io["read_ranges"], layout.TOTAL_BLOCKS, "bio_l_r"),
                    combiner.expand_ranges(left_block_io["write_ranges"], layout.TOTAL_BLOCKS, "bio_l_w"),
                    treat_as_complete_control=False,
                ),
                "right": make_diagnostic_block_io_trace(
                    manifest, "right", digest(right_bytes),
                    combiner.expand_ranges(right_block_io["read_ranges"], layout.TOTAL_BLOCKS, "bio_r_r"),
                    combiner.expand_ranges(right_block_io["write_ranges"], layout.TOTAL_BLOCKS, "bio_r_w"),
                    treat_as_complete_control=False,
                ),
            }
            combiner.combine_bytes(base_bytes, left_bytes, right_bytes, manifest, honest_traces, honest_rep)
            honest_verdict = "accepted"
            honest_reason = None
        except Refusal as exc:
            honest_verdict = "refused"
            honest_reason = str(exc)

        # 2b. Naive decision (treating raw block I/O as if complete): measures what block layer misses!
        naive_rep: dict = {}
        try:
            # Union actual dirty blocks into writes only if block I/O missed dirty? NO — feed exact raw block I/O!
            naive_traces = {
                "left": make_diagnostic_block_io_trace(
                    manifest, "left", digest(left_bytes),
                    combiner.expand_ranges(left_block_io["read_ranges"], layout.TOTAL_BLOCKS, "bio_l_r"),
                    combiner.expand_ranges(left_block_io["write_ranges"], layout.TOTAL_BLOCKS, "bio_l_w"),
                    treat_as_complete_control=True,
                ),
                "right": make_diagnostic_block_io_trace(
                    manifest, "right", digest(right_bytes),
                    combiner.expand_ranges(right_block_io["read_ranges"], layout.TOTAL_BLOCKS, "bio_r_r"),
                    combiner.expand_ranges(right_block_io["write_ranges"], layout.TOTAL_BLOCKS, "bio_r_w"),
                    treat_as_complete_control=True,
                ),
            }
            naive_img = combiner.combine_bytes(base_bytes, left_bytes, right_bytes, manifest, naive_traces, naive_rep)
            naive_verdict = "would_admit"
            naive_reason = None
            naive_sha = digest(naive_img)
        except Refusal as exc:
            naive_verdict = "refused"
            naive_reason = str(exc)
            naive_sha = None

        out["block_io_below_fs"] = {
            "available": True,
            "honest_verdict": honest_verdict,
            "honest_reason": honest_reason,
            "naive_verdict": naive_verdict,
            "naive_would_admit": naive_verdict == "would_admit",
            "naive_reason": naive_reason,
            "naive_output_sha256": naive_sha,
            "left_io_read_ranges": left_block_io["read_ranges"],
            "left_io_write_ranges": left_block_io["write_ranges"],
            "right_io_read_ranges": right_block_io["read_ranges"],
            "right_io_write_ranges": right_block_io["write_ranges"],
        }
    else:
        out["block_io_below_fs"] = {"available": False, "honest_verdict": "refused", "honest_reason": "block I/O trace unavailable"}

    # 3. Candidate: format-blind block merge with filesystem-supplied dependencies (unmodified stable/combiner.py!)
    cand_rep: dict = {}
    merged_bytes: bytearray | None = None
    try:
        traces = {
            "left": receipt_to_tracked_trace(left_receipt, manifest, "left", expected_image_sha=digest(left_bytes)),
            "right": receipt_to_tracked_trace(right_receipt, manifest, "right", expected_image_sha=digest(right_bytes)),
        }
        merged_bytes = combiner.combine_bytes(base_bytes, left_bytes, right_bytes, manifest, traces, cand_rep)
        layout.validate_image(merged_bytes)
        out["candidate"] = {
            "verdict": "accepted",
            "decision_model": "format_blind_block_merge_with_fs_dependencies",
            "output_sha256": digest(merged_bytes),
            "report": cand_rep,
        }
    except Refusal as exc:
        out["candidate"] = {
            "verdict": "refused",
            "decision_model": "format_blind_block_merge_with_fs_dependencies",
            "reason": str(exc),
            "report": cand_rep,
        }
        if cand_rep.get("conflicts"):
            out["candidate"]["conflict_diagnostic"] = layout.explain_block_conflicts(
                base_bytes, left_bytes, right_bytes, cand_rep["conflicts"]
            )
    return {"comparisons": out, "merged_bytes": merged_bytes}
