"""CLI for the experimental stable-slot disk image format and format-blind combiner."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter
import uuid

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import BLOCK, Refusal, require
from merge import digest, encode, load, read_file, rename_new
from stable.combiner import (
    PROFILE_PARTITION,
    PROFILE_TRACKED,
    fast_scan,
    manifest_ok,
    trace_ok,
    merge_folder,
    verify_folder,
)
from stable.layout import (
    HEADER_BLOCKS,
    IMAGE_SIZE,
    catalog_summary,
    explain_block_conflicts,
    init_image,
    slot_for_name,
    validate_image,
)
from stable.recorder import StableVolume


def _write_new_image(dst: Path, raw: bytes | bytearray) -> str:
    dst = Path(dst)
    require(not os.path.lexists(dst), f"output already exists: {dst}")
    fd, tmp = tempfile.mkstemp(prefix=".tributary-stable-", dir=dst.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            require(f.write(raw) == len(raw), "short write")
            f.flush()
            os.fsync(f.fileno())
        rename_new(tmp, dst)
        parent = os.open(dst.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return digest(raw)


def build_manifest(
    base_bytes: bytes | bytearray,
    profile: str = PROFILE_TRACKED,
    partitions: dict | None = None,
    points: dict | None = None,
    lineage: str | None = None,
) -> dict:
    pts = points or {
        "base": "pt_" + uuid.uuid4().hex[:16],
        "left": "pt_" + uuid.uuid4().hex[:16],
        "right": "pt_" + uuid.uuid4().hex[:16],
    }
    m = {
        "profile": profile,
        "lineage": lineage or uuid.uuid4().hex,
        "points": pts,
        "parents": {"left": pts["base"], "right": pts["base"]},
        "size": len(base_bytes),
        "block_size": BLOCK,
        "base_sha256": digest(base_bytes),
        "immutable_blocks": [[0, HEADER_BLOCKS]],
    }
    if profile == PROFILE_PARTITION:
        require(partitions is not None, "partitions required for partition profile")
        m["partitions"] = partitions
    return m


def cmd_init(args):
    buf = init_image()
    if args.from_dir:
        vol = StableVolume(buf, tracked=False)
        vol.import_dir(args.from_dir)
    validate_image(buf)
    sha = _write_new_image(args.image, buf)
    return {"status": "initialized", "image": str(args.image), "size": IMAGE_SIZE, "sha256": sha}


def cmd_inspect(args):
    raw = read_file(args.image, expected=IMAGE_SIZE)
    cat = validate_image(raw)
    return {
        "status": "valid",
        "format": "experimental-stable-slot-v1",
        "size": len(raw),
        "sha256": digest(raw),
        "file_count": len(cat.files),
        "deleted_count": len(cat.deleted),
        "files": catalog_summary(cat),
        "deleted": {str(s): {"name": d.name, "generation": d.generation} for s, d in sorted(cat.deleted.items())},
    }


def cmd_slot(args):
    s = slot_for_name(args.name)
    return {"name": args.name, "slot": s, "meta_block": HEADER_BLOCKS + s * 16}


def cmd_fork(args):
    base = read_file(args.base, expected=IMAGE_SIZE)
    validate_image(base)
    folder = Path(args.workspace)
    require(not os.path.lexists(folder), "workspace already exists")
    folder.mkdir(mode=0o700)
    manifest = build_manifest(base)
    for name in ("base.img", "left.img", "right.img"):
        _write_new_image(folder / name, base)
    (folder / "manifest.json").write_bytes(encode(manifest))
    for side in ("left", "right"):
        vol = StableVolume(bytearray(base), tracked=True)
        (folder / f"{side}.trace.json").write_bytes(encode(vol.build_trace(manifest, side, base)))
    return {"status": "forked", "workspace": str(folder), "lineage": manifest["lineage"], "points": manifest["points"]}


def _install(path, data):
    """Sync and replace one branch component, then make its name durable."""
    fd, tmp = tempfile.mkstemp(prefix=".branch-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            require(f.write(data) == len(data), "short branch write")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        parent = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _check_ops(ops):
    """Reject unsupported fields before applying any part of a CLI batch."""
    require(type(ops) is list, "ops file must be a JSON list")
    schema = {
        "write": ({"name", "data"}, {"mode", "uid", "gid"}),
        "read": ({"name"}, set()),
        "stat": ({"name"}, set()),
        "chmod": ({"name"}, {"mode", "uid", "gid"}),
        "delete": ({"name"}, set()),
        "list": (set(), {"prefix"}),
        "increment": ({"name"}, {"delta"}),
        "off_duty": ({"name", "peer"}, set()),
        "revert_raw": ({"name"}, set()),
    }
    for i, op in enumerate(ops):
        require(type(op) is dict and type(op.get("op")) is str, f"invalid operation {i}")
        kind = op["op"]
        require(kind in schema, f"unsupported operation: {kind!r}")
        required, optional = schema[kind]
        keys = set(op) - {"op"}
        require(required <= keys <= required | optional, f"invalid fields for {kind} at {i}")
        for key in keys:
            expected = int if key in ("mode", "uid", "gid", "delta") else str
            require(type(op[key]) is expected, f"invalid {key} for {kind} at {i}")


def cmd_apply_ops(args):
    folder = Path(args.workspace)
    side = args.side
    manifest = load(folder / "manifest.json")
    total, _, partitions = manifest_ok(manifest)
    require(manifest["size"] == IMAGE_SIZE, "wrong stable volume geometry")
    require(manifest["immutable_blocks"] == [[0, HEADER_BLOCKS]], "invalid immutable header range")
    require(digest(read_file(folder / "base.img", expected=IMAGE_SIZE)) == manifest["base_sha256"],
            "wrong or stale base")
    ops = load(args.ops)
    _check_ops(ops)
    img_path = folder / f"{side}.img"
    trace_path = folder / f"{side}.trace.json"
    buf = bytearray(read_file(img_path, expected=IMAGE_SIZE))
    prior = load(trace_path)
    # Never upgrade an unknown or interrupted history with a new apply.
    reads, writes = trace_ok(prior, manifest, digest(encode(manifest)), side, total, digest(buf))
    validate_image(buf)
    vol = StableVolume(buf, tracked=not args.untracked)
    vol.reads.update(reads)
    vol.writes.update(writes)
    vol.deleted_history.extend(prior["deleted_history"])
    res = vol.run_ops(ops)
    validate_image(buf)
    mode = "partitioned" if partitions is not None else "tracked"
    trace = vol.build_trace(manifest, side, buf, tracking_mode="unknown" if args.untracked else mode)
    # A read-only or reverted operation can leave the image hash unchanged.
    # Persist a refusal marker first so an interrupted update cannot lose that read.
    _install(trace_path, encode(dict(prior, complete=False)))
    _install(img_path, buf)
    _install(trace_path, encode(trace))
    return {"status": "applied", "side": side, "ops": len(res), "image_sha256": trace["image_sha256"]}


def cmd_diff(args):
    report = {}
    imgs = [read_file(p, expected=IMAGE_SIZE) for p in args.images]
    fast_scan(imgs[0], imgs[1], imgs[2], report)
    report["status"] = "diff only"
    return report


def cmd_merge(args):
    report = {}
    try:
        merge_folder(args.workspace, args.output, report, validator=validate_image)
        report["status"] = "merged"
        return report
    except Refusal as exc:
        if report.get("conflicts"):
            folder = Path(args.workspace)
            try:
                b = read_file(folder / "base.img", expected=IMAGE_SIZE)
                l = read_file(folder / "left.img", expected=IMAGE_SIZE)
                r = read_file(folder / "right.img", expected=IMAGE_SIZE)
                report["conflict_details"] = explain_block_conflicts(b, l, r, report["conflicts"])
            except Exception:
                pass
        report["status"] = "refused"
        report["storage_verdict"] = "refused"
        report["reason"] = str(exc)
        return report


def cmd_verify(args):
    report = {}
    verify_folder(args.workspace, args.output, report, validator=validate_image)
    report["status"] = "verified"
    return report


def cmd_export_dir(args):
    raw = read_file(args.image, expected=IMAGE_SIZE)
    validate_image(raw)
    vol = StableVolume(bytearray(raw), tracked=False)
    return vol.export_dir(args.dest)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s_init = sub.add_parser("init", help="create a fresh 64 MiB stable-slot image")
    s_init.add_argument("image", type=Path)
    s_init.add_argument("--from-dir", type=Path, default=None)

    s_ins = sub.add_parser("inspect", help="independently validate and list files in an image")
    s_ins.add_argument("image", type=Path)

    s_slot = sub.add_parser("slot", help="show deterministic slot index for a canonical path")
    s_slot.add_argument("name")

    s_fork = sub.add_parser("fork", help="create a sealed base + left/right workspace")
    s_fork.add_argument("base", type=Path)
    s_fork.add_argument("workspace", type=Path)

    s_run = sub.add_parser("apply", help="run tracked JSON operations on left or right branch")
    s_run.add_argument("workspace", type=Path)
    s_run.add_argument("side", choices=("left", "right"))
    s_run.add_argument("ops", type=Path)
    s_run.add_argument("--untracked", action="store_true")

    s_diff = sub.add_parser("diff", help="block-only three-way diff (no safety claim)")
    s_diff.add_argument("images", type=Path, nargs=3)

    s_merge = sub.add_parser("merge", help="format-blind block merge + independent validator")
    s_merge.add_argument("workspace", type=Path)
    s_merge.add_argument("output", type=Path)

    s_ver = sub.add_parser("verify", help="independently verify a merged image")
    s_ver.add_argument("workspace", type=Path)
    s_ver.add_argument("output", type=Path)

    s_exp = sub.add_parser("export-dir", help="materialize active files into a new directory")
    s_exp.add_argument("image", type=Path)
    s_exp.add_argument("dest", type=Path)

    args = p.parse_args(argv)
    start = perf_counter()
    status = 0
    try:
        fn = {
            "init": cmd_init,
            "inspect": cmd_inspect,
            "slot": cmd_slot,
            "fork": cmd_fork,
            "apply": cmd_apply_ops,
            "diff": cmd_diff,
            "merge": cmd_merge,
            "verify": cmd_verify,
            "export-dir": cmd_export_dir,
        }[args.cmd]
        if args.cmd in ("apply", "merge", "verify"):
            directory = os.open(args.workspace, os.O_DIRECTORY | os.O_RDONLY)
            try:
                fcntl.flock(directory, fcntl.LOCK_EX if args.cmd == "apply" else fcntl.LOCK_SH)
                report = fn(args)
            finally:
                os.close(directory)
        else:
            report = fn(args)
        if report.get("status") == "refused":
            status = 2
    except (Refusal, OSError, ValueError) as exc:
        report = {"status": "refused", "reason": str(exc)}
        status = 2
    report["command"] = args.cmd
    report["elapsed_ms"] = round((perf_counter() - start) * 1000, 3)
    print(json.dumps(report, indent=2))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
