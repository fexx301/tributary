"""Namespace-aware merger for Tributary Disk v2 (profile: tributary-ns-v2).

Explicitly distinct from v1's format-blind 4 KiB block combiner (stable/combiner.py).
Combines immutable chunk-backed roots using ONLY (base_root, left_root, right_root,
manifest, left_trace, right_trace) — never edit scripts — and verifies the newly
constructed root via the independent read-only checker (v2/checker.py).
"""
import copy
import json
from pathlib import Path
import sys
from time import perf_counter
import uuid

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, exact_keys, require
from merge import digest, encode
from v2.checker import verify_root
from v2.store import ChunkStore, PROFILE_V2, ROOT_DIR_ID
from v2.volume import V2Trace


def build_v2_manifest(base_root_sha: str, chunk_size: int, points: dict | None = None, lineage: str | None = None) -> dict:
    pts = points or {
        "base": "pt2_" + uuid.uuid4().hex[:16],
        "left": "pt2_" + uuid.uuid4().hex[:16],
        "right": "pt2_" + uuid.uuid4().hex[:16],
    }
    return {
        "profile": PROFILE_V2,
        "layer": "v2-namespace-aware",
        "lineage": lineage or uuid.uuid4().hex,
        "points": pts,
        "parents": {"left": pts["base"], "right": pts["base"]},
        "base_root_sha256": base_root_sha,
        "chunk_size": chunk_size,
    }


def _parent_map(root: dict) -> dict[str, tuple[str, str]]:
    """Map each non-root node_id -> (parent_dir_id, entry_name)."""
    pm = {}
    for nid, node in root["nodes"].items():
        if node["kind"] == "dir":
            for ename, cid in node["entries"].items():
                pm[cid] = (nid, ename)
    return pm


def _validate_manifest(m: dict) -> str:
    exact_keys(m, "profile layer lineage points parents base_root_sha256 chunk_size", "v2 manifest")
    require(m["profile"] == PROFILE_V2, f"unsupported v2 profile: {m['profile']!r}")
    require(m["layer"] == "v2-namespace-aware", f"invalid v2 layer tag: {m['layer']!r}")
    pts = m["points"]
    exact_keys(pts, "base left right", "v2 points")
    require(all(type(v) is str and v for v in pts.values()) and len(set(pts.values())) == 3, "three distinct point IDs required")
    require(m["parents"] == {"left": pts["base"], "right": pts["base"]}, "wrong parent in v2 manifest")
    require(type(m["base_root_sha256"]) is str and len(m["base_root_sha256"]) == 64, "bad base_root_sha256")
    return digest(encode(m))


def _validate_trace(tr: dict, m: dict, m_sha: str, side: str, root_sha: str) -> V2Trace:
    exact_keys(
        tr,
        "profile side manifest_sha256 base_root_sha256 point_id root_sha256 complete dependency_tracking "
        "reads_name writes_name reads_dir_listing writes_dir_membership "
        "reads_id writes_id reads_content writes_content reads_attr writes_attr",
        f"v2 {side} trace",
    )
    require(tr["profile"] == PROFILE_V2, f"{side}: wrong trace profile")
    require(tr["side"] == side, f"{side}: trace side mismatch")
    require(tr["manifest_sha256"] == m_sha, f"{side}: trace manifest digest mismatch")
    require(tr["base_root_sha256"] == m["base_root_sha256"], f"{side}: trace base digest mismatch")
    require(tr["point_id"] == m["points"][side], f"{side}: trace point ID mismatch")
    require(tr["root_sha256"] == root_sha, f"{side}: trace root digest mismatch")
    require(tr["complete"] is True, f"{side}: incomplete or truncated trace")
    if tr["dependency_tracking"] != "tracked":
        raise Refusal(f"{side}: dependencies unknown or coverage_unknown ({tr['dependency_tracking']!r}); automatic promotion refused")
    return V2Trace.from_dict(tr)


def _diff_root(base: dict, branch: dict, tr: V2Trace, side: str) -> dict:
    """Compute exact structural deltas and verify every observed mutation is covered by `tr`."""
    b_nodes = base["nodes"]
    s_nodes = branch["nodes"]
    b_pm = _parent_map(base)
    s_pm = _parent_map(branch)

    created_ids = set(s_nodes) - set(b_nodes)
    deleted_ids = set(b_nodes) - set(s_nodes)
    common_ids = set(b_nodes) & set(s_nodes)

    for nid in created_ids:
        require(nid in tr.writes_id, f"{side}: unaccounted node creation {nid}")
    for nid in deleted_ids:
        require(nid in branch["tombstones"], f"{side}: deleted node {nid} missing tombstone")
        require(nid in tr.writes_id, f"{side}: unaccounted node deletion {nid}")

    # Directory binding changes
    binding_changes: dict[tuple[str, str], str | None] = {}
    dir_membership_changed: set[str] = set()
    for dir_id in common_ids:
        if b_nodes[dir_id]["kind"] == "dir":
            be = b_nodes[dir_id]["entries"]
            se = s_nodes[dir_id]["entries"]
            if be != se:
                for ename in set(be) | set(se):
                    if be.get(ename) != se.get(ename):
                        require((dir_id, ename) in tr.writes_name, f"{side}: unaccounted name change ({dir_id}, {ename})")
                        binding_changes[(dir_id, ename)] = se.get(ename)
                require(dir_id in tr.writes_dir_membership, f"{side}: unaccounted dir membership change {dir_id}")
                dir_membership_changed.add(dir_id)

    # Renamed/moved common nodes
    moved_nodes: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {}
    for nid in common_ids:
        if nid == ROOT_DIR_ID:
            continue
        if b_pm[nid] != s_pm[nid]:
            moved_nodes[nid] = (b_pm[nid], s_pm[nid])

    # Content and attribute edits on common nodes
    content_edits: dict[str, dict] = {}
    attr_edits: dict[str, dict] = {}
    for nid in common_ids:
        bn, sn = b_nodes[nid], s_nodes[nid]
        require(bn["kind"] == sn["kind"], f"{side}: node kind mutated on {nid}")
        if (bn["mode"], bn["uid"], bn["gid"]) != (sn["mode"], sn["uid"], sn["gid"]):
            require(nid in tr.writes_attr, f"{side}: unaccounted attr change on {nid}")
            attr_edits[nid] = {"mode": sn["mode"], "uid": sn["uid"], "gid": sn["gid"]}
        if bn["kind"] == "file":
            if (bn["size"], bn["content_sha256"], bn["chunks"]) != (sn["size"], sn["content_sha256"], sn["chunks"]):
                require(nid in tr.writes_content, f"{side}: unaccounted content change on {nid}")
                content_edits[nid] = {
                    "size": sn["size"],
                    "content_sha256": sn["content_sha256"],
                    "chunks": sn["chunks"],
                }

    return {
        "created_ids": created_ids,
        "deleted_ids": deleted_ids,
        "binding_changes": binding_changes,
        "dir_membership_changed": dir_membership_changed,
        "moved_nodes": moved_nodes,
        "content_edits": content_edits,
        "attr_edits": attr_edits,
    }


def merge_roots(
    store: ChunkStore,
    manifest: dict,
    left_root_sha: str,
    right_root_sha: str,
    left_trace_dict: dict,
    right_trace_dict: dict,
    report: dict,
    *,
    verify_chunks: bool = True,
    checkpoint=lambda stage: None,
    expected_root: str | None = None,
) -> str:
    """Namespace-aware three-way merge constructing a brand-new immutable root."""
    t0 = perf_counter()
    report.update(
        profile=PROFILE_V2,
        layer="v2-namespace-aware",
        storage_verdict="undecided",
        application_verdict="unchecked",
    )
    try:
        return _merge_roots_impl(
            store,
            manifest,
            left_root_sha,
            right_root_sha,
            left_trace_dict,
            right_trace_dict,
            report,
            t0=t0,
            verify_chunks=verify_chunks,
            checkpoint=checkpoint,
            expected_root=expected_root,
        )
    except Refusal as exc:
        report["storage_verdict"] = "refused"
        report["reason"] = str(exc)
        report["elapsed_ms"] = round((perf_counter() - t0) * 1000, 3)
        raise


def _merge_roots_impl(
    store: ChunkStore,
    manifest: dict,
    left_root_sha: str,
    right_root_sha: str,
    left_trace_dict: dict,
    right_trace_dict: dict,
    report: dict,
    *,
    t0: float,
    verify_chunks: bool = True,
    checkpoint=lambda stage: None,
    expected_root: str | None = None,
) -> str:
    m_sha = _validate_manifest(manifest)
    require(manifest["chunk_size"] == store.chunk_size, "manifest chunk size mismatch")
    base_sha = manifest["base_root_sha256"]
    report["lineage"] = manifest["lineage"]
    report["points"] = manifest["points"]

    # Independent read-only checks on inputs
    t_chk = perf_counter()
    verify_root(store, base_sha, verify_chunk_bytes=verify_chunks)
    verify_root(store, left_root_sha, expected_parent=base_sha, check_parent=True, verify_chunk_bytes=verify_chunks)
    verify_root(store, right_root_sha, expected_parent=base_sha, check_parent=True, verify_chunk_bytes=verify_chunks)
    t_chk_ms = round((perf_counter() - t_chk) * 1000, 3)

    tr_l = _validate_trace(left_trace_dict, manifest, m_sha, "left", left_root_sha)
    tr_r = _validate_trace(right_trace_dict, manifest, m_sha, "right", right_root_sha)

    base = store.get_root(base_sha)
    left = store.get_root(left_root_sha)
    right = store.get_root(right_root_sha)

    require(all(root["chunk_size"] == store.chunk_size for root in (base, left, right)),
            "inconsistent root chunk geometry")
    dl = _diff_root(base, left, tr_l, "left")
    dr = _diff_root(base, right, tr_r, "right")

    # Reject node ID collision between freshly created nodes (should never happen with branch-scoped IDs)
    id_col = dl["created_ids"] & dr["created_ids"]
    if id_col:
        raise Refusal(f"created node ID collision: {sorted(id_col)[0]}")

    # ---- 5-axis dependency conflict detection ----
    conflicts: dict[str, list] = {}

    def record_conflict(kind: str, items):
        if items:
            conflicts[kind] = sorted(items)

    # 1. Name bindings
    record_conflict("name_ww", [list(x) for x in (tr_l.writes_name & tr_r.writes_name)])
    record_conflict("name_left_w_right_r", [list(x) for x in (tr_l.writes_name & tr_r.reads_name)])
    record_conflict("name_right_w_left_r", [list(x) for x in (tr_r.writes_name & tr_l.reads_name)])

    # 2. Directory membership vs complete directory listings
    record_conflict("dir_list_left_w_right_r", tr_l.writes_dir_membership & tr_r.reads_dir_listing)
    record_conflict("dir_list_right_w_left_r", tr_r.writes_dir_membership & tr_l.reads_dir_listing)

    # 3. Node identity lifecycle (deletes / tombstones vs any peer use/edit)
    l_touches = tr_l.reads_id | tr_l.writes_id | tr_l.reads_content | tr_l.writes_content | tr_l.reads_attr | tr_l.writes_attr
    r_touches = tr_r.reads_id | tr_r.writes_id | tr_r.reads_content | tr_r.writes_content | tr_r.reads_attr | tr_r.writes_attr
    record_conflict("id_ww", tr_l.writes_id & tr_r.writes_id)
    record_conflict("id_left_w_right_use", (tr_l.writes_id - dl["created_ids"]) & r_touches)
    record_conflict("id_right_w_left_use", (tr_r.writes_id - dr["created_ids"]) & l_touches)

    # 4. File contents
    record_conflict("content_ww", tr_l.writes_content & tr_r.writes_content)
    record_conflict("content_left_w_right_r", tr_l.writes_content & tr_r.reads_content)
    record_conflict("content_right_w_left_r", tr_r.writes_content & tr_l.reads_content)

    # 5. Node attributes
    record_conflict("attr_ww", tr_l.writes_attr & tr_r.writes_attr)
    record_conflict("attr_left_w_right_r", tr_l.writes_attr & tr_r.reads_attr)
    record_conflict("attr_right_w_left_r", tr_r.writes_attr & tr_l.reads_attr)

    # 6. Dual move of same node (even to distinct destinations!)
    dual_moves = set(dl["moved_nodes"]) & set(dr["moved_nodes"])
    record_conflict("dual_rename", dual_moves)

    report["conflicts"] = conflicts
    if conflicts:
        first_k = next(iter(conflicts))
        report["storage_verdict"] = "refused"
        report["elapsed_ms"] = round((perf_counter() - t0) * 1000, 3)
        raise Refusal(f"{first_k}: {conflicts[first_k][0]}")

    # ---- Construct brand-new immutable merged root ----
    t_build = perf_counter()
    merged = copy.deepcopy(base)
    merged["parent"] = base_sha

    # Add newly created nodes from both branches
    for branch, delta in ((left, dl), (right, dr)):
        for nid in delta["created_ids"]:
            merged["nodes"][nid] = copy.deepcopy(branch["nodes"][nid])

    # Apply directory binding changes from both branches
    for delta in (dl, dr):
        for (dir_id, ename), target_id in delta["binding_changes"].items():
            require(dir_id in merged["nodes"], f"stale parent directory {dir_id} deleted by peer")
            entries = merged["nodes"][dir_id]["entries"]
            if target_id is None:
                entries.pop(ename, None)
            else:
                entries[ename] = target_id

    # Apply content and attribute updates on surviving nodes
    for delta in (dl, dr):
        for nid, cedit in delta["content_edits"].items():
            require(nid in merged["nodes"], f"edit target {nid} deleted by peer")
            merged["nodes"][nid].update(cedit)
        for nid, aedit in delta["attr_edits"].items():
            require(nid in merged["nodes"], f"attr target {nid} deleted by peer")
            merged["nodes"][nid].update(aedit)

    # Apply deletions & preserve explicit tombstones
    for branch, delta in ((left, dl), (right, dr)):
        for nid in delta["deleted_ids"]:
            merged["nodes"].pop(nid, None)
            merged["tombstones"][nid] = copy.deepcopy(branch["tombstones"][nid])

    # Guard against cross-branch directory ancestry cycles BEFORE publishing!
    # Check reachability & acyclicity in-memory on merged
    visited = set()
    stack = set()

    def _check_acyclic(nid: str):
        if nid in stack:
            raise Refusal(f"ancestry_cycle: cross-branch directory move created cycle at {nid}")
        if nid in visited:
            raise Refusal(f"duplicate_link: node {nid} reachable via multiple parents")
        if nid not in merged["nodes"]:
            raise Refusal(f"stale_reference: node {nid} missing or deleted by peer")
        visited.add(nid)
        node = merged["nodes"][nid]
        if node["kind"] == "dir":
            stack.add(nid)
            for cid in node["entries"].values():
                _check_acyclic(cid)
            stack.remove(nid)

    _check_acyclic(ROOT_DIR_ID)
    orphans = set(merged["nodes"]) - visited
    if orphans:
        raise Refusal(f"ancestry_cycle_or_orphan: detached cycle/orphan node {sorted(orphans)[0]}")

    t_build_ms = round((perf_counter() - t_build) * 1000, 3)

    # Publish new immutable root & independently verify with v2/checker.py
    t_pub = perf_counter()
    bytes_before = store.physical_bytes_written
    if expected_root is None:
        merged_sha = store.put_root(merged, checkpoint=checkpoint)
    else:
        # Read-only preflight: never publish a reconstructed candidate.
        merged_sha = digest(encode(merged))
        require(merged_sha == expected_root, "candidate differs from the sealed branch merge")
    check_res = verify_root(store, merged_sha, expected_parent=base_sha, check_parent=True, verify_chunk_bytes=verify_chunks)
    t_pub_ms = round((perf_counter() - t_pub) * 1000, 3)

    report.update(
        storage_verdict="accepted",
        merged_root_sha256=merged_sha,
        file_count=check_res.file_count,
        dir_count=check_res.dir_count,
        tombstone_count=check_res.tombstone_count,
        total_logical_bytes=check_res.total_logical_bytes,
        unique_chunks=check_res.unique_chunks,
        physical_bytes_written_at_merge=store.physical_bytes_written - bytes_before,
        stage_ms={
            "input_check_ms": t_chk_ms,
            "merge_build_ms": t_build_ms,
            "publish_and_verify_ms": t_pub_ms,
            "total_ms": round((perf_counter() - t0) * 1000, 3),
        },
    )
    return merged_sha
