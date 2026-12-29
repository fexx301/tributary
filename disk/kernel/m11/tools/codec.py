"""M11 userspace evidence codec, bitmap adapter, vector generator, and delta codec.

Key invariants enforced here (and verified offline):
1. Format-blind separation: stable/combiner.py NEVER imports stable/layout.py or this module.
2. Monotonic adapter: translating a native kernel epoch bitmap + receipt into the existing
   `stable-blocks-tracked-v1` trace profile validates every field, checks bitmap lengths,
   proves no prior observations can be stripped, and proves coverage can NEVER be upgraded
   from incomplete/unknown/prewarmed to tracked.
3. Path-bearing deletion diagnostics stay strictly outside combiner decision inputs.
"""
from __future__ import annotations

import hashlib
import json
import lzma
from pathlib import Path
import struct
import sys

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import BLOCK, Refusal, exact_keys, require
from merge import digest, encode, ranges
from stable import combiner, layout
from stable.recorder import StableVolume

BITMAP_BYTES = layout.TOTAL_BLOCKS // 8  # 16,384 / 8 = 2,048 bytes
RECEIPT_VERSION = 1

KNOWN_VECTORS = (
    {"path": "srv/app/calc.lua", "slot": 547, "meta_block": 8768},
    {"path": "etc/tributary/factor.conf", "slot": 98, "meta_block": 1584},
    {"path": "app/col_16.dat", "slot": 943, "meta_block": 15104},
    {"path": "app/col_18.dat", "slot": 943, "meta_block": 15104},
)

KNOWN_VECTOR_DIRS = ["", "app", "etc", "etc/tributary", "srv", "srv/app"]

RECORDING_MODES = (
    "native_uncached",
    "native_cached",
    "fuse_v1_uncached",
    "fuse_v1_cached_diagnostic",
    "block_io_only",
    "image_diff_only",
)

SUPPORTED_PROMOTABLE_MODES = ("native_uncached", "native_cached")


def bitmap_to_blocks(raw: bytes | bytearray) -> set[int]:
    """Decode a 2,048-byte little-endian bitset (matching Linux unsigned long bitmap on x86-64/arm64) into block indices."""
    require(isinstance(raw, (bytes, bytearray)) and len(raw) == BITMAP_BYTES,
            f"bitmap must be exactly {BITMAP_BYTES} bytes, got {len(raw) if isinstance(raw, (bytes, bytearray)) else type(raw)}")
    out: set[int] = set()
    for byte_idx, byte_val in enumerate(raw):
        if byte_val == 0:
            continue
        base = byte_idx * 8
        for bit in range(8):
            if byte_val & (1 << bit):
                out.add(base + bit)
    return out


def blocks_to_bitmap(blocks: set[int] | list[int] | tuple[int, ...]) -> bytes:
    """Encode block indices [0..16383] into canonical 2,048-byte bitmap."""
    buf = bytearray(BITMAP_BYTES)
    for b in blocks:
        require(type(b) is int and 0 <= b < layout.TOTAL_BLOCKS, f"block index out of range: {b!r}")
        buf[b >> 3] |= 1 << (b & 7)
    return bytes(buf)


def verify_known_vectors() -> list[dict]:
    """Verify M11.1 known placement vectors against stable/layout.py."""
    checked = []
    for vec in KNOWN_VECTORS:
        s = layout.slot_for_name(vec["path"])
        mb = layout.slot_meta_block(s)
        require(s == vec["slot"], f"vector {vec['path']}: expected slot {vec['slot']}, got {s}")
        require(mb == vec["meta_block"], f"vector {vec['path']}: expected block {vec['meta_block']}, got {mb}")
        checked.append({"path": vec["path"], "slot": s, "meta_block": mb, "verified": True})
    return checked


def build_known_vector_image() -> tuple[bytearray, dict]:
    """Build the canonical M11.1 known-vector test image (Python reference) for native RO interop."""
    verify_known_vectors()
    img = layout.init_image()
    vol = StableVolume(img, tracked=False)
    files_spec = [
        (
            "srv/app/calc.lua",
            b"return function(x, f)\n  return x * f\nend\n",
            0o644,
            101,
            201,
        ),
        (
            "etc/tributary/factor.conf",
            b"input=6\nfactor=2\nlabel=m11_base\n",
            0o640,
            102,
            202,
        ),
        (
            "app/col_16.dat",
            b"collision-winner-slot-943\n",
            0o600,
            103,
            203,
        ),
    ]
    for path, content, mode, uid, gid in files_spec:
        vol.write_file(path, content, mode=mode, uid=uid, gid=gid)
    cat = layout.validate_image(img, include_data=True)
    meta = {
        "image_size": len(img),
        "image_sha256": digest(img),
        "declared_dirs": list(KNOWN_VECTOR_DIRS),
        "vectors": verify_known_vectors(),
        "collision_probe": {
            "active_path": "app/col_16.dat",
            "colliding_absent_path": "app/col_18.dat",
            "shared_slot": 943,
            "shared_meta_block": 15104,
        },
        "catalog": layout.catalog_summary(cat),
        "files": {
            name: {
                "slot": e.slot,
                "meta_block": layout.slot_meta_block(e.slot),
                "mode": e.mode,
                "uid": e.uid,
                "gid": e.gid,
                "size": e.size,
                "generation": e.generation,
                "payload_sha256": e.payload_sha256,
            }
            for name, e in sorted(cat.files.items())
        },
    }
    return img, meta


def encode_block_delta(base: bytes | bytearray, target: bytes | bytearray) -> bytes:
    """Lossless deduplicated 4 KiB block delta vs base image (xz-compressed for compact evidence storage)."""
    require(len(base) == layout.IMAGE_SIZE and len(target) == layout.IMAGE_SIZE, "delta requires 64 MiB images")
    parts = [struct.pack(">4sI", b"TDL1", layout.BLOCK_SIZE)]
    changed = []
    for blk in range(layout.TOTAL_BLOCKS):
        off = blk * BLOCK
        chunk = target[off : off + BLOCK]
        if chunk != base[off : off + BLOCK]:
            changed.append((blk, chunk))
    parts.append(struct.pack(">I", len(changed)))
    for blk, chunk in changed:
        parts.append(struct.pack(">I", blk))
        parts.append(chunk)
    return lzma.compress(b"".join(parts), preset=6)


def decode_block_delta(base: bytes | bytearray, delta_xz: bytes) -> bytearray:
    """Reconstruct exact 64 MiB target image from base + deduplicated block delta."""
    require(len(base) == layout.IMAGE_SIZE, "base image must be 64 MiB")
    raw = lzma.decompress(delta_xz)
    require(len(raw) >= 12, "truncated delta header")
    magic, blk_sz, count = struct.unpack_from(">4sII", raw, 0)
    require(magic == b"TDL1" and blk_sz == BLOCK, "bad delta header")
    expected_len = 12 + count * (4 + BLOCK)
    require(len(raw) == expected_len, f"delta length mismatch: {len(raw)} != {expected_len}")
    out = bytearray(base)
    pos = 12
    prev_blk = -1
    for _ in range(count):
        (blk,) = struct.unpack_from(">I", raw, pos)
        pos += 4
        require(0 <= blk < layout.TOTAL_BLOCKS and blk > prev_blk, f"invalid or unsorted delta block {blk}")
        prev_blk = blk
        off = blk * BLOCK
        out[off : off + BLOCK] = raw[pos : pos + BLOCK]
        pos += BLOCK
    return out


def validate_receipt(receipt: dict, manifest: dict, side: str, expected_image_sha: str | None = None) -> tuple[set[int], set[int]]:
    """Strictly validate a native kernel branch receipt.

    Schema (fixed exact keys):
      version, side, epoch_id, epoch_gen, manifest_sha256, base_sha256, point_id,
      image_sha256, recording_mode, mount_policy, complete, coverage_valid,
      epoch_prewarmed, io_errors, open_handles_at_freeze, frozen,
      read_bitmap_sha256, write_bitmap_sha256, reads, writes,
      prior_receipt_sha256, telemetry
    """
    exact_keys(
        receipt,
        "version side epoch_id epoch_gen manifest_sha256 base_sha256 point_id "
        "image_sha256 recording_mode mount_policy complete coverage_valid "
        "epoch_prewarmed io_errors open_handles_at_freeze frozen "
        "read_bitmap_sha256 write_bitmap_sha256 reads writes "
        "prior_receipt_sha256 telemetry",
        f"{side} native receipt",
    )
    require(receipt["version"] == RECEIPT_VERSION, f"{side}: unsupported receipt version {receipt['version']!r}")
    require(receipt["side"] == side, f"{side}: receipt side mismatch")
    require(type(receipt["epoch_id"]) is str and len(receipt["epoch_id"]) >= 4, f"{side}: bad epoch_id")
    require(type(receipt["epoch_gen"]) is int and receipt["epoch_gen"] >= 1, f"{side}: bad epoch_gen")
    m_sha = digest(encode(manifest))
    require(receipt["manifest_sha256"] == m_sha, f"{side}: receipt manifest_sha256 mismatch")
    require(receipt["base_sha256"] == manifest["base_sha256"], f"{side}: receipt base_sha256 mismatch")
    require(receipt["point_id"] == manifest["points"][side], f"{side}: receipt point_id mismatch")
    require(type(receipt["image_sha256"]) is str and len(receipt["image_sha256"]) == 64, f"{side}: bad image_sha256")
    if expected_image_sha is not None:
        require(receipt["image_sha256"] == expected_image_sha, f"{side}: image digest mismatch vs receipt")
    require(receipt["recording_mode"] in RECORDING_MODES, f"{side}: unknown recording_mode {receipt['recording_mode']!r}")
    require(type(receipt["mount_policy"]) is dict, f"{side}: mount_policy must be dict")
    require(type(receipt["complete"]) is bool, f"{side}: complete must be bool")
    require(type(receipt["coverage_valid"]) is bool, f"{side}: coverage_valid must be bool")
    require(type(receipt["epoch_prewarmed"]) is bool, f"{side}: epoch_prewarmed must be bool")
    require(type(receipt["frozen"]) is bool, f"{side}: frozen must be bool")
    require(type(receipt["io_errors"]) is int and receipt["io_errors"] >= 0, f"{side}: bad io_errors")
    require(type(receipt["open_handles_at_freeze"]) is int and receipt["open_handles_at_freeze"] >= 0,
            f"{side}: bad open_handles_at_freeze")
    require(type(receipt["telemetry"]) is dict, f"{side}: telemetry must be dict")

    reads = combiner.expand_ranges(receipt["reads"], layout.TOTAL_BLOCKS, f"{side}.receipt.reads")
    writes = combiner.expand_ranges(receipt["writes"], layout.TOTAL_BLOCKS, f"{side}.receipt.writes")

    # Verify raw bitmap digests match the canonical ranges 1-to-1!
    require(digest(blocks_to_bitmap(reads)) == receipt["read_bitmap_sha256"],
            f"{side}: read_bitmap_sha256 disagrees with reads ranges")
    require(digest(blocks_to_bitmap(writes)) == receipt["write_bitmap_sha256"],
            f"{side}: write_bitmap_sha256 disagrees with writes ranges")
    return reads, writes


def receipt_to_tracked_trace(
    receipt: dict,
    manifest: dict,
    side: str,
    *,
    prior_receipt: dict | None = None,
    expected_image_sha: str | None = None,
    allow_diagnostic_modes: bool = False,
) -> dict:
    """Monotonic, non-upgrading adapter from native kernel receipt -> stable/combiner.py trace profile.

    Security invariants proven by construction and unit tests:
    1. NEVER upgrades coverage: if receipt is incomplete, unfrozen, has coverage_valid=False,
       epoch_prewarmed=True, io_errors>0, open_handles_at_freeze>0, or uses a non-promotable
       recording mode, output has dependency_tracking='unknown' (or complete=False) which
       stable/combiner.py MUST refuse.
    2. NEVER strips prior observations: if prior_receipt is supplied, requires receipt.reads >= prior.reads,
       receipt.writes >= prior.writes, receipt.epoch_gen > prior.epoch_gen, and receipt.prior_receipt_sha256
       == digest(encode(prior_receipt)). Any violation raises Refusal immediately.
    3. Path-bearing deletion diagnostics are NOT placed in combiner decision inputs (`deleted_history` is []).
    """
    reads, writes = validate_receipt(receipt, manifest, side, expected_image_sha=expected_image_sha)

    if prior_receipt is not None:
        prior_reads, prior_writes = validate_receipt(prior_receipt, manifest, side)
        require(prior_receipt["complete"] is True, f"{side}: cannot continue from incomplete prior receipt")
        require(prior_receipt["coverage_valid"] is True and not prior_receipt["epoch_prewarmed"],
                f"{side}: cannot upgrade coverage from invalid prior receipt")
        prior_sha = digest(encode(prior_receipt))
        require(receipt["prior_receipt_sha256"] == prior_sha,
                f"{side}: prior_receipt_sha256 mismatch (stale or forged chain)")
        require(receipt["epoch_gen"] > prior_receipt["epoch_gen"],
                f"{side}: non-monotonic epoch_gen {receipt['epoch_gen']} <= {prior_receipt['epoch_gen']}")
        require(prior_reads <= reads,
                f"{side}: adapter refusal — prior read observation stripped ({len(prior_reads - reads)} blocks missing)")
        require(prior_writes <= writes,
                f"{side}: adapter refusal — prior write observation stripped ({len(prior_writes - writes)} blocks missing)")

    mode_ok = receipt["recording_mode"] in SUPPORTED_PROMOTABLE_MODES or (
        allow_diagnostic_modes and receipt["recording_mode"] in ("fuse_v1_uncached",)
    )
    is_fully_covered = (
        receipt["complete"] is True
        and receipt["frozen"] is True
        and receipt["coverage_valid"] is True
        and receipt["epoch_prewarmed"] is False
        and receipt["io_errors"] == 0
        and receipt["open_handles_at_freeze"] == 0
        and mode_ok
    )

    return {
        "side": side,
        "manifest_sha256": receipt["manifest_sha256"],
        "base_sha256": receipt["base_sha256"],
        "point_id": receipt["point_id"],
        "image_sha256": receipt["image_sha256"],
        "complete": bool(receipt["complete"] and receipt["frozen"] and receipt["io_errors"] == 0),
        "dependency_tracking": "tracked" if is_fully_covered else "unknown",
        "reads": ranges(reads),
        "writes": ranges(writes),
        # Keep path-bearing deletion diagnostics strictly outside combiner decision inputs!
        "deleted_history": [],
    }


def build_native_receipt(
    *,
    manifest: dict,
    side: str,
    epoch_id: str,
    epoch_gen: int,
    image_sha256: str,
    recording_mode: str,
    mount_policy: dict,
    complete: bool,
    coverage_valid: bool,
    epoch_prewarmed: bool,
    frozen: bool,
    io_errors: int,
    open_handles_at_freeze: int,
    reads: set[int],
    writes: set[int],
    prior_receipt_sha256: str | None = None,
    telemetry: dict | None = None,
) -> dict:
    """Construct a canonical M11 native receipt matching validate_receipt()."""
    read_bmp = blocks_to_bitmap(reads)
    write_bmp = blocks_to_bitmap(writes)
    return {
        "version": RECEIPT_VERSION,
        "side": side,
        "epoch_id": epoch_id,
        "epoch_gen": epoch_gen,
        "manifest_sha256": digest(encode(manifest)),
        "base_sha256": manifest["base_sha256"],
        "point_id": manifest["points"][side],
        "image_sha256": image_sha256,
        "recording_mode": recording_mode,
        "mount_policy": mount_policy,
        "complete": complete,
        "coverage_valid": coverage_valid,
        "epoch_prewarmed": epoch_prewarmed,
        "io_errors": io_errors,
        "open_handles_at_freeze": open_handles_at_freeze,
        "frozen": frozen,
        "read_bitmap_sha256": digest(read_bmp),
        "write_bitmap_sha256": digest(write_bmp),
        "reads": ranges(reads),
        "writes": ranges(writes),
        "prior_receipt_sha256": prior_receipt_sha256,
        "telemetry": dict(telemetry or {}),
    }


def make_diagnostic_block_io_trace(
    manifest: dict,
    side: str,
    image_sha256: str,
    io_reads: set[int],
    io_writes: set[int],
    *,
    treat_as_complete_control: bool = False,
) -> dict:
    """Build a trace from raw block-layer I/O observed below the filesystem (M11.3 comparison #2).

    By default (`treat_as_complete_control=False`), dependency_tracking is 'unknown' because
    a block device cannot prove the absence of cache hits. Setting `treat_as_complete_control=True`
    is used ONLY in the negative comparison to measure what a naive block-I/O-only merger
    would admit or refuse!
    """
    return {
        "side": side,
        "manifest_sha256": digest(encode(manifest)),
        "base_sha256": manifest["base_sha256"],
        "point_id": manifest["points"][side],
        "image_sha256": image_sha256,
        "complete": True,
        "dependency_tracking": "tracked" if treat_as_complete_control else "unknown",
        "reads": ranges(io_reads),
        "writes": ranges(io_writes),
        "deleted_history": [],
    }
