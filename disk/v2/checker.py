"""Separate read-only integrity checker for Tributary Disk v2 immutable snapshots.

Walks reachable objects from root_dir_id and verifies:
  - root schema, format, version, chunk_size, parentage types
  - every reachable chunk exists and matches its SHA-256 and declared length
  - every regular file's full content SHA-256 and byte length match its chunks
  - acyclic directory DAG (no cycles, no duplicate parent links / hidden hard links)
  - canonical entry names, valid modes/uids/gids (no special mode bits 0o7000)
  - no stale references to tombstoned IDs and no unreachable dangling nodes
"""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, exact_keys, require
from merge import digest
from v2.store import (
    ChunkStore,
    EMPTY_SHA256,
    FORMAT_NAME,
    FORMAT_VERSION,
    ROOT_DIR_ID,
    validate_component,
)


@dataclass(frozen=True)
class CheckReport:
    root_sha256: str
    file_count: int
    dir_count: int
    tombstone_count: int
    total_logical_bytes: int
    unique_chunks: int
    paths: dict[str, dict]


def verify_root(
    store: ChunkStore,
    root_sha: str,
    *,
    expected_parent: str | None = None,
    check_parent: bool = False,
    verify_chunk_bytes: bool = True,
) -> CheckReport:
    """Read-only verification of one immutable root snapshot in `store`."""
    root = store.get_root(root_sha)
    exact_keys(root, "format version chunk_size parent root_dir_id nodes tombstones", "v2 root")
    require(root["format"] == FORMAT_NAME, f"bad v2 format: {root['format']!r}")
    require(root["version"] == FORMAT_VERSION, f"unsupported v2 version: {root['version']!r}")
    cs = root["chunk_size"]
    require(type(cs) is int and cs > 0 and cs % 4096 == 0, f"invalid chunk_size: {cs!r}")
    parent = root["parent"]
    require(parent is None or (type(parent) is str and len(parent) == 64), f"invalid parent digest: {parent!r}")
    if check_parent:
        require(parent == expected_parent, f"invalid parentage: got {parent!r}, expected {expected_parent!r}")
    if parent is not None:
        require(store.root_path(parent).is_file(), f"missing parent root object: {parent}")

    root_id = root["root_dir_id"]
    require(root_id == ROOT_DIR_ID, f"unexpected root_dir_id: {root_id!r}")
    nodes = root["nodes"]
    tombstones = root["tombstones"]
    require(type(nodes) is dict and root_id in nodes, "missing root directory node")
    require(type(tombstones) is dict, "tombstones must be dict")

    # Verify tombstones are disjoint from active nodes
    tomb_overlap = set(nodes) & set(tombstones)
    if tomb_overlap:
        raise Refusal(f"stale active/tombstone overlap: {sorted(tomb_overlap)[0]}")
    for tid, trec in tombstones.items():
        require(type(trec) is dict and trec.get("id") == tid, f"malformed tombstone: {tid!r}")
        require(trec.get("kind") in ("file", "dir"), f"invalid tombstone kind: {tid!r}")

    visited: set[str] = set()
    active_stack: set[str] = set()
    seen_chunks: set[str] = set()
    paths: dict[str, dict] = {}
    file_count = 0
    dir_count = 0
    total_logical = 0

    def walk(node_id: str, rel_path: str):
        nonlocal file_count, dir_count, total_logical
        require(node_id not in active_stack, f"namespace ancestry cycle detected at {node_id}")
        require(node_id not in visited, f"duplicate parent link / non-tree reference to {node_id}")
        require(node_id not in tombstones, f"stale reference to tombstoned node {node_id}")
        require(node_id in nodes, f"dangling reference to missing node {node_id}")
        node = nodes[node_id]
        require(type(node) is dict and node.get("id") == node_id, f"malformed node record {node_id}")
        kind = node.get("kind")
        require(kind in ("dir", "file"), f"unsupported node kind {kind!r} on {node_id}")
        mode = node.get("mode")
        uid = node.get("uid")
        gid = node.get("gid")
        require(type(mode) is int and 0 <= mode <= 0o777, f"unsupported mode {mode!r} on {node_id}")
        require(type(uid) is int and 0 <= uid < (1 << 32), f"invalid uid on {node_id}")
        require(type(gid) is int and 0 <= gid < (1 << 32), f"invalid gid on {node_id}")

        visited.add(node_id)
        if kind == "dir":
            exact_keys(node, "id kind mode uid gid entries", f"dir node {node_id}")
            entries = node["entries"]
            require(type(entries) is dict, f"dir entries must be dict on {node_id}")
            dir_count += 1
            paths[rel_path or "."] = {"id": node_id, "kind": "dir", "mode": mode, "uid": uid, "gid": gid}
            active_stack.add(node_id)
            try:
                for ename in sorted(entries):
                    validate_component(ename)
                    child_id = entries[ename]
                    require(type(child_id) is str and child_id, f"invalid child ID in {node_id}/{ename}")
                    child_path = f"{rel_path}/{ename}" if rel_path else ename
                    walk(child_id, child_path)
            finally:
                active_stack.remove(node_id)
        else:
            exact_keys(node, "id kind mode uid gid size content_sha256 chunks", f"file node {node_id}")
            size = node["size"]
            csha = node["content_sha256"]
            chunks = node["chunks"]
            require(type(size) is int and size >= 0, f"invalid size on {node_id}")
            require(type(csha) is str and len(csha) == 64, f"invalid content_sha256 on {node_id}")
            require(type(chunks) is list, f"chunks must be list on {node_id}")

            acc_size = 0
            hasher = hashlib.sha256() if verify_chunk_bytes else None
            for idx, item in enumerate(chunks):
                require(type(item) is list and len(item) == 2, f"malformed chunk ref on {node_id}")
                h, ln = item
                require(type(h) is str and len(h) == 64 and type(ln) is int and 0 < ln <= cs,
                        f"invalid chunk ref ({h!r}, {ln!r}) on {node_id}")
                # All chunks except possibly the last must be full chunk_size for canonical chunking
                if idx < len(chunks) - 1:
                    require(ln == cs, f"non-canonical short interior chunk {idx} on {node_id}")
                if verify_chunk_bytes:
                    raw = store.get_chunk(h, verify=True)
                    require(len(raw) == ln, f"chunk length mismatch on {node_id} chunk {h}")
                    hasher.update(raw)
                else:
                    require(store.has_chunk(h), f"missing chunk {h} on {node_id}")
                    require(store.chunk_path(h).stat().st_size == ln, f"chunk size mismatch on {node_id} chunk {h}")
                seen_chunks.add(h)
                acc_size += ln

            require(acc_size == size, f"file length mismatch on {node_id}: chunks sum {acc_size} != {size}")
            if size == 0:
                require(len(chunks) == 0 and csha == EMPTY_SHA256, f"invalid empty file metadata on {node_id}")
            elif verify_chunk_bytes:
                require(hasher.hexdigest() == csha, f"file content digest mismatch on {node_id}")

            file_count += 1
            total_logical += size
            paths[rel_path] = {
                "id": node_id,
                "kind": "file",
                "mode": mode,
                "uid": uid,
                "gid": gid,
                "size": size,
                "content_sha256": csha,
            }

    walk(root_id, "")

    # Reject unreachable dangling nodes left inside root["nodes"]
    unreachable = set(nodes) - visited
    if unreachable:
        raise Refusal(f"unreachable orphan node(s) in root: {sorted(unreachable)[0]}")

    return CheckReport(
        root_sha256=root_sha,
        file_count=file_count,
        dir_count=dir_count,
        tombstone_count=len(tombstones),
        total_logical_bytes=total_logical,
        unique_chunks=len(seen_chunks),
        paths=paths,
    )
