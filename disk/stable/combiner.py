"""Format-blind generic block combiner for three-way merges.

This module MUST NOT import stable.layout or parse filenames, slot structures,
directory trees, or edit scripts. It operates strictly on 4 KiB blocks,
lineage/geometry manifests, and block-level access or ownership evidence.
"""
import os
from pathlib import Path
import sys
import tempfile

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import BLOCK, Refusal, exact_keys, require
from merge import (
    CAP,
    META_CAP,
    NAMES,
    SIDES,
    digest,
    encode,
    load,
    ranges,
    read_file,
    rename_new,
)

PROFILE_TRACKED = "stable-blocks-tracked-v1"
PROFILE_PARTITION = "stable-blocks-partition-v1"
PROFILES = (PROFILE_TRACKED, PROFILE_PARTITION)


def expand_ranges(raw_ranges, total_blocks: int, label: str) -> set[int]:
    """Validate canonical [start, count] block range list and return block indices."""
    require(type(raw_ranges) is list, f"{label}: block ranges must be a list")
    out: set[int] = set()
    prev_end = -1
    for item in raw_ranges:
        require(
            type(item) is list
            and len(item) == 2
            and type(item[0]) is int
            and type(item[1]) is int,
            f"{label}: malformed block range {item!r}",
        )
        start, count = item
        require(0 <= start and count > 0 and start + count <= total_blocks,
                f"{label}: block range out of bounds {item!r}")
        require(start >= prev_end, f"{label}: unsorted or overlapping block range {item!r}")
        out.update(range(start, start + count))
        prev_end = start + count
    return out


def fast_scan(base: bytes | bytearray, left: bytes | bytearray, right: bytes | bytearray, report: dict):
    """Exact 4 KiB three-way block diff, equivalent to merge.scan, using chunk pre-checks."""
    require(len(base) == len(left) == len(right), "unequal disk lengths")
    require(len(base) > 0 and len(base) % BLOCK == 0, "unaligned disk size")
    n = len(base)
    changes = [set(), set()]
    same = set()
    stride = BLOCK * 256  # 1 MiB super-chunk; identical slices skip 256 block compares at C speed

    for chunk_start in range(0, n, stride):
        chunk_end = min(chunk_start + stride, n)
        b_chunk = base[chunk_start:chunk_end]
        l_chunk = left[chunk_start:chunk_end]
        r_chunk = right[chunk_start:chunk_end]
        l_diff = l_chunk != b_chunk
        r_diff = r_chunk != b_chunk
        if not l_diff and not r_diff:
            continue
        for pos in range(chunk_start, chunk_end, BLOCK):
            end = pos + BLOCK
            idx = pos // BLOCK
            b = base[pos:end]
            a_chg = l_diff and left[pos:end] != b
            c_chg = r_diff and right[pos:end] != b
            if a_chg:
                changes[0].add(idx)
            if c_chg:
                changes[1].add(idx)
            if a_chg and c_chg and left[pos:end] == right[pos:end]:
                same.add(idx)

    first, second = changes
    overlap = first & second
    report.update(
        block_size=BLOCK,
        image_bytes=n,
        bytes_scanned=3 * n,
        changed_blocks=dict(left=len(first), right=len(second), both=len(overlap)),
        ranges=dict(
            left=ranges(first - second),
            right=ranges(second - first),
            both_identical=ranges(same),
            both_different=ranges(overlap - same),
        ),
    )
    return changes


def manifest_ok(m: dict) -> tuple[int, set[int], dict | None]:
    """Validate format-blind block lineage manifest. Rejects edit scripts or unknown keys."""
    require(type(m) is dict, "invalid or incomplete manifest")
    profile = m.get("profile")
    require(profile in PROFILES, f"unsupported block combiner profile: {profile!r}")
    if profile == PROFILE_TRACKED:
        exact_keys(
            m,
            "profile lineage points parents size block_size base_sha256 immutable_blocks",
            "manifest",
        )
    else:
        exact_keys(
            m,
            "profile lineage points parents size block_size base_sha256 immutable_blocks partitions",
            "manifest",
        )
    require(type(m["lineage"]) is str and len(m["lineage"]) >= 16, "missing lineage")
    pts = m["points"]
    exact_keys(pts, "base left right", "point IDs")
    require(
        all(type(v) is str and len(v) > 0 for v in pts.values()) and len(set(pts.values())) == 3,
        "three distinct point IDs required",
    )
    require(
        m["parents"] == {"left": pts["base"], "right": pts["base"]},
        "wrong parent: branches lack a common base point",
    )
    require(
        type(m["size"]) is int
        and BLOCK <= m["size"] <= CAP
        and m["size"] % BLOCK == 0
        and type(m["block_size"]) is int
        and m["block_size"] == BLOCK,
        "bad geometry",
    )
    require(type(m["base_sha256"]) is str and len(m["base_sha256"]) == 64, "bad base digest")
    require(len(encode(m)) <= META_CAP, "manifest too large")

    total_blocks = m["size"] // BLOCK
    immutable = expand_ranges(m["immutable_blocks"], total_blocks, "immutable_blocks")

    partitions = None
    if profile == PROFILE_PARTITION:
        p = m["partitions"]
        exact_keys(p, "left right shared_readonly", "partitions")
        p_left = expand_ranges(p["left"], total_blocks, "partitions.left")
        p_right = expand_ranges(p["right"], total_blocks, "partitions.right")
        p_ro = expand_ranges(p["shared_readonly"], total_blocks, "partitions.shared_readonly")
        require(not (p_left & p_right), "ownership partitions overlap between left and right")
        require(not ((p_left | p_right) & immutable), "ownership partition overlaps immutable blocks")
        require(not ((p_left | p_right) & p_ro), "ownership partition overlaps shared_readonly blocks")
        partitions = {"left": p_left, "right": p_right, "shared_readonly": p_ro}

    return total_blocks, immutable, partitions


def trace_ok(tr: dict, m: dict, m_sha: str, side: str, total_blocks: int, img_sha: str):
    """Validate one branch's block access trace without parsing image contents."""
    exact_keys(
        tr,
        "side manifest_sha256 base_sha256 point_id image_sha256 complete dependency_tracking reads writes deleted_history",
        f"{side} trace",
    )
    require(tr["side"] == side, f"{side}: trace side mismatch")
    require(tr["manifest_sha256"] == m_sha, f"{side}: trace manifest digest mismatch")
    require(tr["base_sha256"] == m["base_sha256"], f"{side}: trace base digest mismatch")
    require(tr["point_id"] == m["points"][side], f"{side}: trace point ID mismatch")
    require(tr["complete"] is True, f"{side}: incomplete or truncated trace")
    require(tr["image_sha256"] == img_sha, f"{side}: branch image digest disagrees with trace")
    require(type(tr["deleted_history"]) is list, f"{side}: malformed deleted_history")

    expected_tracking = "tracked" if m["profile"] == PROFILE_TRACKED else "partitioned"
    if tr["dependency_tracking"] != expected_tracking:
        raise Refusal(
            f"{side}: dependencies unknown or untracked ({tr['dependency_tracking']!r}); "
            "automatic promotion refused"
        )

    reads = expand_ranges(tr["reads"], total_blocks, f"{side}.reads")
    writes = expand_ranges(tr["writes"], total_blocks, f"{side}.writes")
    return reads, writes


def combine_bytes(
    base: bytes | bytearray,
    left: bytes | bytearray,
    right: bytes | bytearray,
    manifest: dict,
    traces: dict[str, dict],
    report: dict,
) -> bytearray:
    """Pure in-memory format-blind three-way block merge.

    Receives ONLY block images, lineage manifest and block access traces.
    """
    total_blocks, immutable, partitions = manifest_ok(manifest)
    m_sha = digest(encode(manifest))
    report["profile"] = manifest["profile"]
    report["lineage"] = manifest["lineage"]
    report["points"] = manifest["points"]

    for name, raw in (("base", base), ("left", left), ("right", right)):
        require(len(raw) == manifest["size"], f"size mismatch: {name}")
    base_sha = digest(base)
    require(base_sha == manifest["base_sha256"], "wrong or stale base image")

    changes = fast_scan(base, left, right, report)
    accesses = {}
    for idx, side in enumerate(SIDES):
        raw = left if side == "left" else right
        require(side in traces, f"missing trace: {side}")
        reads, writes = trace_ok(traces[side], manifest, m_sha, side, total_blocks, digest(raw))
        unaccounted = changes[idx] - writes
        if unaccounted:
            raise Refusal(f"{side}: unaccounted block change at block {min(unaccounted)}")
        imm_hit = writes & immutable
        if imm_hit:
            raise Refusal(f"{side}: immutable block written at block {min(imm_hit)}")
        if partitions is not None:
            outside_w = writes - partitions[side]
            if outside_w:
                raise Refusal(f"{side}: write outside ownership partition at block {min(outside_w)}")
            allowed_r = partitions[side] | partitions["shared_readonly"] | immutable
            outside_r = reads - allowed_r
            if outside_r:
                raise Refusal(f"{side}: read outside ownership partition at block {min(outside_r)}")
        accesses[side] = (reads, writes)

    (ra, wa), (rb, wb) = accesses["left"], accesses["right"]
    conflicts = {
        "both_write": ranges(wa & wb),
        "left_writes_right_reads": ranges(wa & rb),
        "right_writes_left_reads": ranges(wb & ra),
    }
    active_conflicts = {k: v for k, v in conflicts.items() if v}
    report["conflicts"] = active_conflicts
    report["trace_blocks"] = {
        "left_reads": len(ra),
        "left_writes": len(wa),
        "right_reads": len(rb),
        "right_writes": len(wb),
    }
    if active_conflicts:
        reason = ", ".join(f"{k} at block {v[0][0]}" for k, v in active_conflicts.items())
        raise Refusal(reason)

    # Pure 4 KiB block splice: left and right changed sets are guaranteed disjoint
    assert not (changes[0] & changes[1])
    out = bytearray(base)
    for branch, dirty in ((left, changes[0]), (right, changes[1])):
        for blk in dirty:
            off = blk * BLOCK
            out[off : off + BLOCK] = branch[off : off + BLOCK]
    report["blocks_copied"] = len(changes[0]) + len(changes[1])
    report["bytes_copied"] = report["blocks_copied"] * BLOCK
    report["output_sha256"] = digest(out)
    return out


def validate_folder(folder: Path, report: dict):
    folder = Path(folder)
    manifest = load(folder / "manifest.json")
    manifest_ok(manifest)
    src = [read_file(folder / f"{n}.img", expected=manifest["size"]) for n in NAMES]
    traces = {side: load(folder / f"{side}.trace.json") for side in SIDES}
    return src, manifest, traces


def merge_folder(
    folder: Path | str,
    out: Path | str,
    report: dict,
    validator=None,
    checkpoint=lambda stage: None,
):
    """Combine three sealed images into a new file with atomic no-clobber publication.

    If `validator` is supplied, it is called on the reopened temporary image BEFORE
    publication; this module remains format-blind.
    """
    folder, out = Path(folder), Path(out)
    report.update(
        bytes_written=0,
        published=False,
        storage_verdict="undecided",
        application_verdict="unchecked",
    )
    require(not os.path.lexists(out), "output already exists")
    checkpoint("validation")
    src, manifest, traces = validate_folder(folder, report)
    image = combine_bytes(src[0], src[1], src[2], manifest, traces, report)
    fd, tmp = tempfile.mkstemp(prefix=".tributary-stable-", dir=out.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            for pos in range(0, len(image), BLOCK * 256):
                chunk = image[pos : pos + BLOCK * 256]
                require(f.write(chunk) == len(chunk), "short output write")
                report["bytes_written"] += len(chunk)
                if pos == 0:
                    checkpoint("first_write")
            f.flush()
            checkpoint("before_fsync")
            os.fsync(f.fileno())
        checkpoint("after_fsync")
        actual = read_file(tmp, expected=len(image))
        require(actual == image, "output readback mismatch")
        if validator is not None:
            validator(actual)
            report["format_validated"] = True
        else:
            report["format_validated"] = False
        report["sha256"] = digest(actual)
        checkpoint("before_publish")
        rename_new(tmp, out)
        report["published"] = True
        report["storage_verdict"] = "accepted"
        checkpoint("after_publish")
        parent = os.open(out.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        checkpoint("synced")
    finally:
        Path(tmp).unlink(missing_ok=True)


def verify_folder(folder: Path | str, out: Path | str, report: dict, validator=None):
    """Reopen inputs and published output, re-run format-blind combine and optional validator."""
    folder, out = Path(folder), Path(out)
    src, manifest, traces = validate_folder(folder, report)
    expected = combine_bytes(src[0], src[1], src[2], manifest, traces, report)
    actual = read_file(out, expected=manifest["size"])
    require(actual == expected, "output differs from format-blind block merge")
    if validator is not None:
        validator(actual)
        report["format_validated"] = True
    else:
        report["format_validated"] = False
    report.update(
        sha256=digest(actual),
        storage_verdict="verified",
        application_verdict="unchecked",
    )
