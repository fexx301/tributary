"""Experimental stable-slot disk image format and independent validator.

Layout (big-endian, 64 MiB default, 4 KiB blocks):
  - Blocks 0..15 (16 blocks = 65,536 bytes): immutable format header (block 0) + zero padding.
  - Blocks 16..16383 (16,368 blocks): 1,023 slots of 16 blocks each (65,536 bytes/slot).
    Each slot s in [0..1022]:
      * Block 16 + 16*s: slot metadata block (allocation, type, mode, uid, gid,
        payload length, per-slot generation, payload SHA-256, canonical UTF-8 name,
        metadata SHA-256).
      * Blocks 16 + 16*s + 1 .. 16 + 16*s + 15: 15 payload blocks (up to 61,440 bytes).

No global mutable free list, inode counter, parent timestamp, journal or root hash.
This module is strictly separate from stable/combiner.py (which never imports it).
"""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import BLOCK as BLOCK_SIZE, Refusal, require

IMAGE_SIZE = 64 << 20  # 67,108,864 bytes
TOTAL_BLOCKS = IMAGE_SIZE // BLOCK_SIZE  # 16,384
HEADER_BLOCKS = 16
SLOT_COUNT = 1023
BLOCKS_PER_SLOT = 16
META_BLOCKS_PER_SLOT = 1
PAYLOAD_BLOCKS_PER_SLOT = 15
MAX_PAYLOAD_BYTES = PAYLOAD_BLOCKS_PER_SLOT * BLOCK_SIZE  # 61,440 bytes (60 KiB)
MAX_NAME_BYTES = 255
SLOT_BYTES = BLOCKS_PER_SLOT * BLOCK_SIZE  # 65,536 bytes

assert HEADER_BLOCKS + SLOT_COUNT * BLOCKS_PER_SLOT == TOTAL_BLOCKS

HEADER_MAGIC = b"TRIBSTBL"
FORMAT_VERSION = 1
BYTE_ORDER_MARK = b"BE\x00\x00"
HASH_ALGO_MARK = b"SHA256\x00\x00"

SLOT_MAGIC = b"SLOT"
STATE_EMPTY = 0
STATE_ACTIVE = 1
STATE_DELETED = 2
FILE_TYPE_REGULAR = 1

HEADER_CORE = struct.Struct(">8sI4sQIIIIIIII8s")
assert HEADER_CORE.size == 64

SLOT_PREFIX = struct.Struct(">4sIBBHIIIQ32sHH")
assert SLOT_PREFIX.size == 68
NAME_FIELD_BYTES = 256
META_DIGEST_OFFSET = SLOT_PREFIX.size + NAME_FIELD_BYTES  # 324
META_END_OFFSET = META_DIGEST_OFFSET + 32  # 356

ZERO_BLOCK = bytes(BLOCK_SIZE)
ZERO_SLOT = bytes(SLOT_BYTES)
ZERO_SLOT_MV = memoryview(ZERO_SLOT)
ZERO_HEADER_TAIL = bytes(HEADER_BLOCKS * BLOCK_SIZE - 96)
EMPTY_SHA256 = hashlib.sha256(b"").digest()


class SlotCollision(Refusal):
    """Raised when two distinct canonical filenames map to the same slot."""


@dataclass(frozen=True)
class FileEntry:
    slot: int
    name: str
    mode: int
    uid: int
    gid: int
    size: int
    generation: int
    payload_sha256: str
    data: bytes | None = None


@dataclass(frozen=True)
class DeletedEntry:
    slot: int
    name: str
    generation: int


@dataclass(frozen=True)
class ImageCatalog:
    files: dict[str, FileEntry]
    deleted: dict[int, DeletedEntry]
    slots: dict[int, str]


def validate_name(name: str) -> bytes:
    """Validate canonical, case-sensitive UTF-8 path with no aliases or traversal."""
    require(type(name) is str and len(name) > 0, "filename must be a non-empty string")
    require(not name.startswith("/") and not name.endswith("/"), f"non-canonical slash in path: {name!r}")
    require("//" not in name and "\\" not in name, f"non-canonical separator in path: {name!r}")
    for ch in name:
        code = ord(ch)
        require(code >= 0x20 and code != 0x7F, f"control character in path: {name!r}")
    parts = name.split("/")
    for part in parts:
        require(part not in ("", ".", ".."), f"unsupported path component in: {name!r}")
    raw = name.encode("utf-8")
    require(1 <= len(raw) <= MAX_NAME_BYTES, f"filename exceeds {MAX_NAME_BYTES} UTF-8 bytes: {name!r}")
    return raw


def slot_for_name(name: str) -> int:
    """Deterministic mapping: first 8 SHA-256 bytes as unsigned big-endian int mod 1,023."""
    raw = validate_name(name)
    digest = hashlib.sha256(raw).digest()
    return int.from_bytes(digest[:8], "big") % SLOT_COUNT


def slot_meta_block(slot: int) -> int:
    require(type(slot) is int and 0 <= slot < SLOT_COUNT, f"invalid slot index: {slot}")
    return HEADER_BLOCKS + slot * BLOCKS_PER_SLOT


def slot_block_range(slot: int) -> range:
    start = slot_meta_block(slot)
    return range(start, start + BLOCKS_PER_SLOT)


def block_to_slot(block: int) -> int | None:
    if block < HEADER_BLOCKS or block >= TOTAL_BLOCKS:
        return None
    return (block - HEADER_BLOCKS) // BLOCKS_PER_SLOT


def build_header() -> bytes:
    core = HEADER_CORE.pack(
        HEADER_MAGIC,
        FORMAT_VERSION,
        BYTE_ORDER_MARK,
        IMAGE_SIZE,
        BLOCK_SIZE,
        HEADER_BLOCKS,
        SLOT_COUNT,
        BLOCKS_PER_SLOT,
        META_BLOCKS_PER_SLOT,
        PAYLOAD_BLOCKS_PER_SLOT,
        MAX_PAYLOAD_BYTES,
        MAX_NAME_BYTES,
        HASH_ALGO_MARK,
    )
    digest = hashlib.sha256(core).digest()
    return core + digest + ZERO_HEADER_TAIL


EXPECTED_HEADER = build_header()
assert len(EXPECTED_HEADER) == HEADER_BLOCKS * BLOCK_SIZE


def init_image() -> bytearray:
    """Create a fresh 64 MiB experimental stable-slot image with immutable header."""
    buf = bytearray(IMAGE_SIZE)
    buf[: len(EXPECTED_HEADER)] = EXPECTED_HEADER
    return buf


def encode_slot_meta(
    slot: int,
    state: int,
    name: str,
    mode: int,
    uid: int,
    gid: int,
    payload_len: int,
    generation: int,
    payload_sha256: bytes,
) -> bytes:
    require(0 <= slot < SLOT_COUNT, f"slot out of range: {slot}")
    require(state in (STATE_ACTIVE, STATE_DELETED), f"invalid slot state: {state}")
    raw_name = validate_name(name)
    require(slot_for_name(name) == slot, f"slot mismatch for {name!r}")
    require(type(mode) is int and 0 <= mode <= 0o777, f"unsupported mode: {oct(mode) if type(mode) is int else mode!r}")
    require(type(uid) is int and 0 <= uid < (1 << 32), f"invalid uid: {uid}")
    require(type(gid) is int and 0 <= gid < (1 << 32), f"invalid gid: {gid}")
    require(type(generation) is int and 1 <= generation < (1 << 64), f"invalid generation: {generation}")
    require(type(payload_sha256) is bytes and len(payload_sha256) == 32, "invalid payload digest")
    if state == STATE_ACTIVE:
        require(type(payload_len) is int and 0 <= payload_len <= MAX_PAYLOAD_BYTES,
                f"payload size {payload_len} exceeds {MAX_PAYLOAD_BYTES}")
    else:
        require(payload_len == 0 and payload_sha256 == EMPTY_SHA256, "deleted slot must have empty payload")
    prefix = SLOT_PREFIX.pack(
        SLOT_MAGIC,
        slot,
        state,
        FILE_TYPE_REGULAR,
        mode,
        uid,
        gid,
        payload_len,
        generation,
        payload_sha256,
        len(raw_name),
        0,
    )
    name_padded = raw_name + bytes(NAME_FIELD_BYTES - len(raw_name))
    body = prefix + name_padded
    meta_digest = hashlib.sha256(body).digest()
    return body + meta_digest + bytes(BLOCK_SIZE - META_END_OFFSET)


def decode_slot_meta(slot: int, block: bytes | memoryview) -> dict | None:
    """Decode and validate one 4 KiB metadata block. Returns None if EMPTY."""
    require(len(block) == BLOCK_SIZE, f"slot {slot}: short metadata block")
    if block == ZERO_BLOCK:
        return None
    raw_bytes = bytes(block)
    magic, idx, state, ftype, mode, uid, gid, plen, gen, psha, nlen, flags = SLOT_PREFIX.unpack_from(raw_bytes, 0)
    require(magic == SLOT_MAGIC, f"slot {slot}: bad slot magic")
    require(idx == slot, f"slot {slot}: mismatched embedded slot index {idx}")
    require(state in (STATE_ACTIVE, STATE_DELETED), f"slot {slot}: invalid state {state}")
    require(ftype == FILE_TYPE_REGULAR, f"slot {slot}: unsupported file type {ftype}")
    require(mode <= 0o777, f"slot {slot}: unsupported special mode bits {oct(mode)}")
    require(flags == 0, f"slot {slot}: unsupported flags {flags}")
    require(gen >= 1, f"slot {slot}: invalid generation 0")
    require(1 <= nlen <= MAX_NAME_BYTES, f"slot {slot}: invalid name length {nlen}")
    name_field = raw_bytes[SLOT_PREFIX.size : META_DIGEST_OFFSET]
    require(name_field[nlen:] == bytes(NAME_FIELD_BYTES - nlen), f"slot {slot}: non-zero name padding")
    try:
        name = name_field[:nlen].decode("utf-8")
    except UnicodeDecodeError:
        raise Refusal(f"slot {slot}: invalid UTF-8 filename") from None
    validate_name(name)
    require(slot_for_name(name) == slot, f"slot {slot}: filename {name!r} hashes to slot {slot_for_name(name)}")
    stored_meta_sha = raw_bytes[META_DIGEST_OFFSET:META_END_OFFSET]
    require(hashlib.sha256(raw_bytes[:META_DIGEST_OFFSET]).digest() == stored_meta_sha,
            f"slot {slot}: metadata digest mismatch")
    require(raw_bytes[META_END_OFFSET:] == bytes(BLOCK_SIZE - META_END_OFFSET),
            f"slot {slot}: non-zero metadata tail padding")
    if state == STATE_ACTIVE:
        require(0 <= plen <= MAX_PAYLOAD_BYTES, f"slot {slot}: payload length {plen} out of bounds")
    else:
        require(plen == 0 and psha == EMPTY_SHA256, f"slot {slot}: deleted slot carries payload")
    return dict(
        slot=slot,
        state=state,
        name=name,
        mode=mode,
        uid=uid,
        gid=gid,
        payload_len=plen,
        generation=gen,
        payload_sha256=psha,
    )


def validate_header(data: bytes | bytearray | memoryview, require_full_size: bool = False) -> None:
    hdr_len = HEADER_BLOCKS * BLOCK_SIZE
    if require_full_size:
        require(len(data) == IMAGE_SIZE, f"invalid image length {len(data)} (expected {IMAGE_SIZE})")
    else:
        require(len(data) in (hdr_len, IMAGE_SIZE), f"invalid header/image length {len(data)}")
    mv = memoryview(data)
    header_bytes = bytes(mv[:hdr_len])
    if header_bytes != EXPECTED_HEADER:
        # Provide a more specific reason when possible
        if header_bytes[:8] != HEADER_MAGIC:
            raise Refusal("wrong header magic")
        core = header_bytes[:64]
        if hashlib.sha256(core).digest() != header_bytes[64:96]:
            raise Refusal("header digest mismatch")
        if header_bytes[96:] != ZERO_HEADER_TAIL:
            raise Refusal("non-zero header padding")
        raise Refusal("unsupported format version, byte order or geometry in header")


def validate_image(data: bytes | bytearray | memoryview, include_data: bool = False) -> ImageCatalog:
    """Independent format validator. Checks header, every slot, digests and path prefixes."""
    validate_header(data, require_full_size=True)
    raw = data if isinstance(data, (bytes, bytearray)) else bytes(data)
    files: dict[str, FileEntry] = {}
    deleted: dict[int, DeletedEntry] = {}
    slots: dict[int, str] = {}

    for s in range(SLOT_COUNT):
        base_off = (HEADER_BLOCKS + s * BLOCKS_PER_SLOT) * BLOCK_SIZE
        slot_chunk = raw[base_off : base_off + SLOT_BYTES]
        if slot_chunk == ZERO_SLOT:
            continue
        meta = decode_slot_meta(s, slot_chunk[:BLOCK_SIZE])
        payload_region = slot_chunk[BLOCK_SIZE:]
        if meta is None:
            # Metadata block was zero, so payload must also be zero (otherwise orphaned payload)
            raise Refusal(f"slot {s}: non-zero payload in empty slot")
        if meta["state"] == STATE_DELETED:
            require(payload_region == ZERO_SLOT[BLOCK_SIZE:], f"slot {s}: non-zero payload in deleted slot")
            deleted[s] = DeletedEntry(slot=s, name=meta["name"], generation=meta["generation"])
            continue
        plen = meta["payload_len"]
        payload = bytes(payload_region[:plen])
        require(hashlib.sha256(payload).digest() == meta["payload_sha256"],
                f"slot {s} ({meta['name']}): payload digest mismatch")
        # Require canonical zero tail in payload region (C-speed bytes compare)
        tail = payload_region[plen:]
        if tail != ZERO_SLOT[: len(tail)]:
            raise Refusal(f"slot {s} ({meta['name']}): non-zero payload tail")
        entry = FileEntry(
            slot=s,
            name=meta["name"],
            mode=meta["mode"],
            uid=meta["uid"],
            gid=meta["gid"],
            size=plen,
            generation=meta["generation"],
            payload_sha256=meta["payload_sha256"].hex(),
            data=payload if include_data else None,
        )
        files[meta["name"]] = entry
        slots[s] = meta["name"]

    # Reject implicit directory/file prefix collisions (e.g., both "a" and "a/b" active)
    dir_prefixes = set()
    for name in files:
        if "/" in name:
            parts = name.split("/")[:-1]
            cur = parts[0]
            dir_prefixes.add(cur)
            for p in parts[1:]:
                cur = cur + "/" + p
                dir_prefixes.add(cur)
    prefix_conflicts = sorted(dir_prefixes & set(files))
    if prefix_conflicts:
        raise Refusal(f"path used as both file and implicit directory: {prefix_conflicts[0]}")

    return ImageCatalog(files=files, deleted=deleted, slots=slots)


def explain_block_conflicts(base_bytes: bytes, left_bytes: bytes, right_bytes: bytes, conflicts: dict) -> list[dict]:
    """Separate diagnostic helper: map refused block ranges to slot indices and paths.

    Never called by the format-blind combiner itself.
    """
    blocks = set()
    for rng_list in conflicts.values():
        for start, count in rng_list:
            blocks.update(range(start, start + count))
    touched_slots = sorted({b_slot for b in blocks if (b_slot := block_to_slot(b)) is not None})
    details = []
    for s in touched_slots:
        off = slot_meta_block(s) * BLOCK_SIZE
        names = {}
        for label, raw in (("base", base_bytes), ("left", left_bytes), ("right", right_bytes)):
            try:
                m = decode_slot_meta(s, raw[off : off + BLOCK_SIZE])
                names[label] = None if m is None else {
                    "name": m["name"],
                    "state": "active" if m["state"] == STATE_ACTIVE else "deleted",
                }
            except Refusal:
                names[label] = {"name": "<invalid>", "state": "corrupt"}
        paths = sorted({v["name"] for v in names.values() if v and v["name"] != "<invalid>"})
        details.append({"slot": s, "paths": paths, "states": names})
    return details


def catalog_summary(cat: ImageCatalog) -> dict:
    """Deterministic comparable representation of active files (ignoring slot generation)."""
    return {
        name: {
            "slot": e.slot,
            "mode": e.mode,
            "uid": e.uid,
            "gid": e.gid,
            "size": e.size,
            "payload_sha256": e.payload_sha256,
        }
        for name, e in sorted(cat.files.items())
    }
