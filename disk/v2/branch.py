"""Locked branch workspace, session lifecycle, coverage gating, and quarantine/promote for v2 (tributary-ns-v2).

Mirrors M5's safety discipline for v2 immutable chunk stores:
  - Exclusive/shared workspace lock via fcntl.flock on workspace dir FD
  - Persistent incomplete marker written & fsynced BEFORE exposing a FUSE mount
  - Refuses to resume or promote interrupted, incomplete, untracked, or coverage_unknown histories
  - Quarantine-then-promote: merge writes a quarantined candidate metadata + root, runs independent
    application checks on a read-only mount or export, and atomically promotes ONLY the checked digest.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from merge import digest, encode
from v2.checker import verify_root
from v2.merger import build_v2_manifest, merge_roots, _validate_trace
from v2.store import ChunkStore, DEFAULT_CHUNK_SIZE, PROFILE_V2, make_empty_root
from v2.volume import V2Trace, V2Volume


REQUIRED_MOUNT_POLICY = {
    "direct_io": True,
    "keep_cache": False,
    "enable_writeback_cache": False,
    "enable_acl": False,
    "entry_timeout": 0.0,
    "attr_timeout": 0.0,
    "quiescent_start": True,
}


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_json(path: Path, obj: dict) -> str:
    raw = encode(obj)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return digest(raw)


@contextmanager
def workspace_lock(ws_dir: Path, exclusive: bool = True):
    ws_dir = Path(ws_dir).resolve()
    ws_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(ws_dir, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield ws_dir
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def evaluate_coverage(mount_config: dict, workload_flags: dict | None = None) -> tuple[str, list[str]]:
    """Return ('tracked', []) if mount & workload satisfy coverage contract, else ('coverage_unknown', reasons)."""
    reasons: list[str] = []
    for k, expected in REQUIRED_MOUNT_POLICY.items():
        actual = mount_config.get(k)
        if actual != expected:
            reasons.append(f"mount_policy_violation:{k}={actual!r}!=required({expected!r})")

    flags = workload_flags or {}
    known = {"uses_advisory_locks", "uses_shared_mmap", "has_cross_branch_reads",
             "has_external_effects", "unknown_dependency"}
    if set(flags) - known:
        reasons.append("unknown workload flags")
    if flags.get("uses_advisory_locks"):
        reasons.append("out_of_coverage:advisory_locks_kernel_local_invisible_to_pyfuse3")
    if flags.get("uses_shared_mmap"):
        reasons.append("out_of_coverage:shared_mmap_untracked_memory_writes")
    if flags.get("has_cross_branch_reads"):
        reasons.append("out_of_coverage:cross_branch_or_external_read_outside_mount")
    if flags.get("has_external_effects"):
        reasons.append("out_of_coverage:non_replayable_external_side_effects")
    if flags.get("unknown_dependency"):
        reasons.append(f"out_of_coverage:{flags['unknown_dependency']}")

    return ("tracked", []) if not reasons else ("coverage_unknown", reasons)


def init_workspace(
    ws_dir: Path,
    seed_fn=None,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    sync_chunks: bool = True,
    lineage: str | None = None,
) -> dict:
    """Create a fresh v2 workspace with clean base root and bound manifest."""
    ws_dir = Path(ws_dir).resolve()
    with workspace_lock(ws_dir, exclusive=True):
        store = ChunkStore(ws_dir / "store", chunk_size=chunk_size, sync_chunks=sync_chunks)
        empty_sha = store.put_root(make_empty_root(chunk_size=chunk_size))
        vol = V2Volume(store, empty_sha, side="base", nonce="v2base0001")
        if seed_fn is not None:
            seed_fn(vol)
        base_sha, _ = vol.seal()
        verify_root(store, base_sha, verify_chunk_bytes=True)

        manifest = build_v2_manifest(base_sha, chunk_size, lineage=lineage)
        m_sha = atomic_write_json(ws_dir / "manifest.json", manifest)
        (ws_dir / "base_root.txt").write_text(base_sha + "\n")
        _fsync_dir(ws_dir)
        return {
            "workspace": str(ws_dir),
            "base_root_sha256": base_sha,
            "manifest_sha256": m_sha,
            "manifest": manifest,
        }


def load_manifest(ws_dir: Path) -> dict:
    p = Path(ws_dir) / "manifest.json"
    require(p.is_file(), f"missing manifest.json in {ws_dir}")
    return json.loads(p.read_text())


def _sealed_history(ws, side, manifest):
    """Read one complete receipt under the workspace lock and bind it to its trace."""
    sp, tp, rp = (ws / f"{side}{suffix}" for suffix in
                  (".session.json", ".trace.json", "_root.txt"))
    require(sp.is_file(), f"{side}: missing session receipt")
    receipt = json.loads(sp.read_bytes())
    require(receipt.get("state") == "sealed" and receipt.get("complete") is True,
            f"{side}: interrupted or incomplete session")
    require(tp.is_file() and rp.is_file(), f"{side}: trace loss or missing root")
    raw = tp.read_bytes()
    root = rp.read_text().strip()
    require(receipt.get("trace_sha256") == digest(raw), f"{side}: trace receipt mismatch")
    require(receipt.get("profile") == PROFILE_V2 and receipt.get("side") == side
            and receipt.get("root_sha256") == root
            and receipt.get("base_root_sha256") == manifest["base_root_sha256"],
            f"{side}: wrong receipt lineage")
    mode, _ = evaluate_coverage(receipt["mount_config"], receipt["workload_flags"])
    require(mode == receipt.get("dependency_tracking") == "tracked",
            f"{side}: coverage_unknown or untracked session")
    trace = json.loads(raw)
    _validate_trace(trace, manifest, digest(encode(manifest)), side, root)
    return root, trace


def prepare_branch_session(ws_dir: Path, side: str, mount_config: dict, workload_flags: dict | None = None) -> V2Volume:
    """Validate clean start & persist incomplete marker BEFORE exposing the FUSE mount."""
    require(side in ("left", "right"), f"invalid branch side: {side!r}")
    ws_dir = Path(ws_dir).resolve()
    manifest = load_manifest(ws_dir)
    base_sha = manifest["base_root_sha256"]
    m_sha = digest(encode(manifest))

    sess_path = ws_dir / f"{side}.session.json"
    trace_path = ws_dir / f"{side}.trace.json"
    root_path = ws_dir / f"{side}_root.txt"

    # A remount must preserve the prior tree AND its read history, even when
    # the last operation changed no bytes. Keep the original fork as parent.
    store = ChunkStore(ws_dir / "store", chunk_size=manifest["chunk_size"], sync_chunks=True)
    verify_root(store, base_sha, verify_chunk_bytes=True)
    vol = V2Volume(store, base_sha, side=side)
    if any(p.exists() for p in (sess_path, trace_path, root_path)):
        root, trace = _sealed_history(ws_dir, side, manifest)
        require(json.loads(sess_path.read_bytes()).get("history_version") == 2,
                "legacy mount history cannot be resumed, replay on a fresh fork")
        verify_root(store, root, expected_parent=base_sha, check_parent=True, verify_chunk_bytes=True)
        vol.root = store.get_root(root)
        vol.trace = V2Trace.from_dict(trace)

    # Persist incomplete markers BEFORE mount is exposed!
    tracking_mode, coverage_reasons = evaluate_coverage(mount_config, workload_flags)
    session_marker = {
        "profile": PROFILE_V2,
        "side": side,
        "state": "in_progress",
        "complete": False,
        "dependency_tracking": "unknown",
        "intended_tracking_mode": tracking_mode,
        "coverage_reasons": coverage_reasons,
        "mount_config": mount_config,
        "workload_flags": workload_flags or {},
        "base_root_sha256": base_sha,
        "manifest_sha256": m_sha,
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    atomic_write_json(sess_path, session_marker)
    atomic_write_json(
        trace_path,
        {
            "profile": PROFILE_V2,
            "side": side,
            "manifest_sha256": m_sha,
            "base_root_sha256": base_sha,
            "point_id": manifest["points"][side],
            "root_sha256": base_sha,
            "complete": False,
            "dependency_tracking": "unknown",
            "reads_name": [],
            "writes_name": [],
            "reads_dir_listing": [],
            "writes_dir_membership": [],
            "reads_id": [],
            "writes_id": [],
            "reads_content": [],
            "writes_content": [],
            "reads_attr": [],
            "writes_attr": [],
        },
    )
    root_path.unlink(missing_ok=True)
    return vol


def seal_branch_session(
    ws_dir: Path,
    side: str,
    vol: V2Volume,
    mount_config: dict,
    *,
    workload_flags: dict | None = None,
    callback_counts: dict | None = None,
    rejected_ops: list | None = None,
) -> dict:
    """Seal immutable v2 root snapshot, verify read-only, and atomically install bound trace + session receipt."""
    ws_dir = Path(ws_dir).resolve()
    manifest = load_manifest(ws_dir)
    base_sha = manifest["base_root_sha256"]

    marker = json.loads((ws_dir / f"{side}.session.json").read_bytes())
    require(marker.get("state") == "in_progress" and marker["side"] == side == vol.side
            and marker["manifest_sha256"] == digest(encode(manifest))
            and vol.base_root_sha == base_sha
            and marker["mount_config"] == mount_config
            and marker["workload_flags"] == (workload_flags or {}),
            "session context changed during mount")
    tracking_mode, coverage_reasons = evaluate_coverage(mount_config, workload_flags)
    if not vol.tracked:
        tracking_mode = "unknown"
        coverage_reasons.append("volume_untracked")

    root_sha, trace_obj = vol.seal(manifest, tracking_mode=tracking_mode)
    # Re-verify sealed root independently before publishing trace!
    chk = verify_root(vol.store, root_sha, expected_parent=base_sha, check_parent=True, verify_chunk_bytes=True)

    # Atomically install root pointer, trace, and sealed session metadata
    root_tmp = ws_dir / f".{side}_root.tmp"
    with root_tmp.open("w") as stream:
        stream.write(root_sha + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(root_tmp, ws_dir / f"{side}_root.txt")
    _fsync_dir(ws_dir)

    trace_sha = atomic_write_json(ws_dir / f"{side}.trace.json", trace_obj)
    sess_receipt = {
        "profile": PROFILE_V2,
        "side": side,
        "state": "sealed",
        "history_version": 2,
        "complete": True,
        "dependency_tracking": tracking_mode,
        "coverage_reasons": coverage_reasons,
        "mount_config": mount_config,
        "workload_flags": workload_flags or {},
        "base_root_sha256": base_sha,
        "root_sha256": root_sha,
        "trace_sha256": trace_sha,
        "file_count": chk.file_count,
        "dir_count": chk.dir_count,
        "tombstone_count": chk.tombstone_count,
        "callback_counts": callback_counts or {},
        "rejected_ops": rejected_ops or [],
        "sealed_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    atomic_write_json(ws_dir / f"{side}.session.json", sess_receipt)
    return sess_receipt


def merge_workspace_quarantine(ws_dir: Path, quarantine_name: str = "candidate") -> dict:
    """Merge sealed left & right branches into a quarantined candidate (never auto-promotes!)."""
    ws_dir = Path(ws_dir).resolve()
    with workspace_lock(ws_dir, exclusive=True):
        manifest = load_manifest(ws_dir)
        store = ChunkStore(ws_dir / "store", chunk_size=manifest["chunk_size"], sync_chunks=True)

        l_sha, l_tr = _sealed_history(ws_dir, "left", manifest)
        r_sha, r_tr = _sealed_history(ws_dir, "right", manifest)

        report = {}
        merged_sha = merge_roots(store, manifest, l_sha, r_sha, l_tr, r_tr, report, verify_chunks=True)

        q_dir = ws_dir / "quarantine" / quarantine_name
        q_dir.mkdir(parents=True, exist_ok=True)
        q_meta = {
            "profile": PROFILE_V2,
            "state": "quarantined",
            "storage_verdict": "accepted",
            "application_verdict": "unchecked",
            "promotion_verdict": "not_promoted",
            "merged_root_sha256": merged_sha,
            "base_root_sha256": manifest["base_root_sha256"],
            "left_root_sha256": l_sha,
            "right_root_sha256": r_sha,
            "input_traces": {"left": digest(encode(l_tr)), "right": digest(encode(r_tr))},
            "merge_report": report,
        }
        atomic_write_json(q_dir / "candidate.json", q_meta)
        return q_meta


def promote_quarantine(ws_dir: Path, quarantine_name: str, expected_root_sha: str, app_verdict: dict) -> dict:
    """Atomically promote an exact checked quarantined digest ONLY if app_verdict['passed'] is True."""
    ws_dir = Path(ws_dir).resolve()
    with workspace_lock(ws_dir, exclusive=True):
        q_path = ws_dir / "quarantine" / quarantine_name / "candidate.json"
        require(q_path.is_file(), f"missing quarantined candidate: {q_path}")
        q_meta = json.loads(q_path.read_text())
        require(q_meta["merged_root_sha256"] == expected_root_sha, "quarantine digest mismatch")
        manifest = load_manifest(ws_dir)
        store = ChunkStore(ws_dir / "store", chunk_size=manifest["chunk_size"], sync_chunks=True)
        verify_root(store, expected_root_sha, expected_parent=manifest["base_root_sha256"], check_parent=True, verify_chunk_bytes=True)

        for side in ("left", "right"):
            current, trace = _sealed_history(ws_dir, side, manifest)
            receipt = json.loads((ws_dir / f"{side}.session.json").read_bytes())
            require(receipt.get("history_version") == 2,
                    "legacy mount history cannot be promoted, replay on a fresh fork")
            require(current == q_meta[side + "_root_sha256"] and
                    digest(encode(trace)) == q_meta.get("input_traces", {}).get(side),
                    f"{side}: stale candidate, rerun merge and application check")
        if app_verdict.get("passed") is not True:
            q_meta["application_verdict"] = "rejected"
            q_meta["promotion_verdict"] = "quarantined"
            q_meta["app_check"] = app_verdict
            atomic_write_json(q_path, q_meta)
            return q_meta

        p_dir = ws_dir / "promoted"
        p_dir.mkdir(parents=True, exist_ok=True)
        promoted = {
            **q_meta,
            "state": "promoted",
            "application_verdict": "passed",
            "promotion_verdict": "promoted",
            "app_check": app_verdict,
            "promoted_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        atomic_write_json(p_dir / "promoted.json", promoted)
        return promoted


def export_root_to_dir(store: ChunkStore, root_sha: str, dst: Path) -> dict:
    """Materialize a verified v2 root snapshot into a fresh empty directory."""
    rep = verify_root(store, root_sha, verify_chunk_bytes=True)
    root = store.get_root(root_sha)
    dst = Path(dst).resolve()
    require(not os.path.lexists(dst), f"export destination already exists: {dst}")
    dst.mkdir(parents=True, mode=0o755)
    # Create directories first in depth order
    dirs = [(p, m) for p, m in rep.paths.items() if m["kind"] == "dir" and p != "."]
    dirs.sort(key=lambda x: (x[0].count("/"), x[0]))
    for p, meta in dirs:
        dp = dst / p
        dp.mkdir(parents=True, exist_ok=True)
    for p, meta in sorted(rep.paths.items()):
        if meta["kind"] != "file":
            continue
        node = root["nodes"][meta["id"]]
        raw = store.read_file_bytes(node["chunks"], node["size"], node["content_sha256"])
        fp = dst / p
        fp.write_bytes(raw)
        os.chmod(fp, meta["mode"])
    # Apply directory modes bottom-up so read-only dirs don't block creating children
    for p, meta in reversed(dirs):
        os.chmod(dst / p, meta["mode"])
    return {"root_sha256": root_sha, "files": rep.file_count, "dirs": rep.dir_count}


def import_dir_to_root(store: ChunkStore, src: Path, base_root_sha: str, side: str = "import") -> str:
    """Import an ordinary directory of regular files & subdirs into a v2 root snapshot."""
    src = Path(src).resolve()
    require(src.is_dir(), f"source directory missing: {src}")
    vol = V2Volume(store, base_root_sha, side=side, tracked=False)
    for p in sorted(src.rglob("*")):
        st = p.lstat()
        rel = p.relative_to(src).as_posix()
        mode = stat.S_IMODE(st.st_mode)
        require(not (mode & 0o7000), f"special mode unsupported: {rel}")
        if stat.S_ISDIR(st.st_mode):
            vol.mkdir(rel, mode=mode, uid=st.st_uid, gid=st.st_gid, parents=True)
        elif stat.S_ISREG(st.st_mode):
            require(st.st_nlink == 1, f"hard links unsupported: {rel}")
            vol.write_file(rel, p.read_bytes(), mode=mode, uid=st.st_uid, gid=st.st_gid)
        else:
            raise Refusal(f"unsupported non-regular entry in import: {rel}")
    sha, _ = vol.seal()
    return sha
