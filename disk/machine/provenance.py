"""Mount provenance, writable-path accounting, and boot-manifest validation for M8.

Pure Python stdlib (zero FUSE/cloud imports) so offline verifiers and guest runners share identical checks.
"""
import hashlib
import json
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, exact_keys, require
from merge import digest, encode
from v2.branch import load_manifest, _sealed_history
from v2.checker import verify_root
from v2.merger import merge_roots
from v2.store import ChunkStore, PROFILE_V2

DECLARED_PERSISTENT_PATHS = ("/srv/app", "/etc/tributary")
DISPOSABLE_TMPFS_PATHS = ("/tmp", "/run", "/var/log", "/var/cache", "/var/tmp")
PSEUDO_KERNEL_FS = frozenset({"proc", "sysfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "mqueue", "hugetlbfs", "securityfs", "pstore", "tracefs", "debugfs", "configfs", "fusectl", "bpf", "autofs"})
ALLOWED_RO_PATHS = frozenset({"/", "/bin", "/lib", "/lib64", "/sbin", "/usr", "/etc/resolv.conf", "/etc/hosts", "/etc/hostname"})


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def parse_mountinfo(text: str) -> list[dict]:
    """Parse Linux /proc/self/mountinfo into structured mount entries."""
    entries = []
    for line in text.splitlines():
        if not line.strip():
            continue
        left, sep, right = line.partition(" - ")
        require(sep, "malformed mountinfo record")
        lparts = left.split()
        rparts = right.split()
        require(len(lparts) >= 6 and len(rparts) >= 3, "truncated mountinfo record")
        mount_point = lparts[4]
        mount_opts = lparts[5].split(",")
        fstype = rparts[0]
        source = rparts[1]
        super_opts = rparts[2].split(",")
        is_ro = ("ro" in mount_opts) or ("ro" in super_opts)
        entries.append({
            "mount_point": mount_point,
            "fstype": fstype,
            "source": source,
            "readonly": is_ro,
            "mount_opts": mount_opts,
            "super_opts": super_opts,
        })
    return entries


def audit_mounts(
    mountinfo_text: str,
    *,
    declared_paths: tuple[str, ...] = DECLARED_PERSISTENT_PATHS,
    disposable_paths: tuple[str, ...] = DISPOSABLE_TMPFS_PATHS,
    expect_fuse_persistent: bool = True,
) -> dict:
    """Account for EVERY mount inside the guest and detect any escaped writable persistent path."""
    entries = parse_mountinfo(mountinfo_text)
    accounted = []
    escaped_writable = []
    seen_declared = set()
    seen_disposable = set()
    root_ro = False

    for e in entries:
        mp = e["mount_point"]
        ft = e["fstype"]
        ro = e["readonly"]

        if mp == "/":
            root_ro = ro
            cat = "immutable_system_root" if ro else "UNACCOUNTED_WRITABLE_ROOT"
            if not ro:
                escaped_writable.append({"mount_point": mp, "fstype": ft, "reason": "system root mounted rw"})
        elif mp in declared_paths:
            seen_declared.add(mp)
            if expect_fuse_persistent:
                if ft.startswith("fuse"):
                    cat = "tracked_persistent"
                else:
                    cat = "UNTRACKED_DECLARED_PATH"
                    escaped_writable.append({"mount_point": mp, "fstype": ft, "reason": f"declared path not backed by FUSE ({ft})"})
            else:
                cat = "assembled_readonly_state" if ro else "UNACCOUNTED_WRITABLE_DECLARED"
                if not ro:
                    escaped_writable.append({"mount_point": mp, "fstype": ft, "reason": "standalone assembled path mounted rw"})
        elif mp in disposable_paths:
            if ft == "tmpfs":
                seen_disposable.add(mp)
                cat = "disposable_ephemeral_tmpfs"
            else:
                cat = "UNACCOUNTED_NON_TMPFS_RUNTIME"
                escaped_writable.append({"mount_point": mp, "fstype": ft, "reason": f"disposable path is {ft}, not tmpfs"})
        elif ft in PSEUDO_KERNEL_FS or (ft == "tmpfs" and mp in ("/dev", "/dev/shm")):
            cat = "pseudo_kernel"
        elif ro:
            cat = "readonly_system_bind"
        else:
            cat = "ESCAPED_WRITABLE_PERSISTENT"
            escaped_writable.append({"mount_point": mp, "fstype": ft, "reason": f"writable persistent mount outside declared paths: {mp} ({ft})"})

        accounted.append({
            "mount_point": mp,
            "fstype": ft,
            "source": e["source"],
            "readonly": ro,
            "category": cat,
        })

    missing_declared = sorted(set(declared_paths) - seen_declared) if expect_fuse_persistent else []
    missing_disposable = sorted(set(disposable_paths) - seen_disposable)

    ok = (
        root_ro
        and not escaped_writable
        and not missing_declared
        and not missing_disposable
    )
    return {
        "audit_passed": ok,
        "root_readonly": root_ro,
        "declared_paths_mounted": sorted(seen_declared),
        "disposable_tmpfs_mounted": sorted(seen_disposable),
        "missing_declared_paths": missing_declared,
        "missing_disposable_paths": missing_disposable,
        "escaped_writable_paths": escaped_writable,
        "mount_table": accounted,
    }


def build_boot_manifest(
    *,
    case_id: str,
    system_root_id: str,
    system_root_sha256: str,
    system_root_desc: str,
    workspace_manifest: dict,
    merged_root_sha256: str,
    left_root_sha256: str,
    right_root_sha256: str,
    left_trace_sha256: str,
    right_trace_sha256: str,
    disk_ids: dict,
    declared_paths: tuple[str, ...] = DECLARED_PERSISTENT_PATHS,
    disposable_paths: tuple[str, ...] = DISPOSABLE_TMPFS_PATHS,
) -> dict:
    return {
        "format": "tributary-boot-manifest-v1",
        "profile": PROFILE_V2,
        "case_id": case_id,
        "immutable_system_root": {
            "id": system_root_id,
            "sha256": system_root_sha256,
            "mount_mode": "ro",
            "description": system_root_desc,
            "merged_as_writable_root": False,
        },
        "persistent_volume": {
            "profile": PROFILE_V2,
            "lineage": workspace_manifest["lineage"],
            "chunk_size": workspace_manifest["chunk_size"],
            "manifest_sha256": digest(encode(workspace_manifest)),
            "points": workspace_manifest["points"],
            "parents": workspace_manifest["parents"],
            "disks": disk_ids,
            "base_root_sha256": workspace_manifest["base_root_sha256"],
            "left_root_sha256": left_root_sha256,
            "right_root_sha256": right_root_sha256,
            "merged_root_sha256": merged_root_sha256,
            "trace_sha256s": {"left": left_trace_sha256, "right": right_trace_sha256},
            "declared_paths": list(declared_paths),
        },
        "excluded_ephemeral_state": {
            "tmpfs_paths": list(disposable_paths),
            "labels": [
                "RAM / running processes (cold boot discards branch RAM)",
                "Runtime logs (/var/log on tmpfs)",
                "Temporary scratch & sockets (/tmp, /run, /var/tmp on tmpfs)",
                "Ephemeral caches (/var/cache on tmpfs)",
            ],
        },
    }


def verify_boot_preflight(
    boot_manifest: dict,
    *,
    system_root_path: Path | None,
    store_dir: Path | None,
    expected_system_root_sha: str | None = None,
) -> dict:
    """Strict cold-boot provenance preflight BEFORE booting guest consumer.

    Refuses missing volumes, root digest mismatches, corrupt chunks, and wrong parent lineage.
    """
    exact_keys(
        boot_manifest,
        "format profile case_id immutable_system_root persistent_volume excluded_ephemeral_state",
        "boot manifest",
    )
    require(boot_manifest["format"] == "tributary-boot-manifest-v1", "bad boot manifest format")
    require(boot_manifest["profile"] == PROFILE_V2, "unsupported boot manifest profile")

    sr = boot_manifest["immutable_system_root"]
    require(sr["mount_mode"] == "ro" and sr["merged_as_writable_root"] is False, "system root must be immutable ro")
    if expected_system_root_sha is not None:
        require(sr["sha256"] == expected_system_root_sha, "system root manifest drift")
    if system_root_path is not None:
        require(system_root_path.is_file(), f"missing immutable system root image: {system_root_path}")
        actual_sr_sha = file_sha256(system_root_path)
        require(actual_sr_sha == sr["sha256"], f"immutable system root digest mismatch: {actual_sr_sha} != {sr['sha256']}")
        if expected_system_root_sha is not None:
            require(actual_sr_sha == expected_system_root_sha, "system root drifted from base immutable root")

    pv = boot_manifest["persistent_volume"]
    require(store_dir is not None and store_dir.is_dir(), "missing persistent volume store")
    store = ChunkStore(store_dir, chunk_size=pv["chunk_size"], sync_chunks=False)
    merged_sha = pv["merged_root_sha256"]
    base_sha = pv["base_root_sha256"]
    require(store.root_path(base_sha).is_file(), f"missing base volume root: {base_sha}")
    require(store.root_path(merged_sha).is_file(), f"missing persistent volume root: {merged_sha}")

    # Compare the deployment description with the sealed workspace, even
    # when only an offline system image digest is available.
    ws = store_dir.parent
    manifest = load_manifest(ws)
    require(pv["manifest_sha256"] == digest(encode(manifest)), "workspace manifest drift")
    for key in ("profile", "chunk_size", "lineage", "points", "parents", "base_root_sha256"):
        require(pv[key] == manifest[key], f"boot manifest drift: {key}")
    require(tuple(pv["declared_paths"]) == DECLARED_PERSISTENT_PATHS, "persistent path drift")
    require(tuple(boot_manifest["excluded_ephemeral_state"]["tmpfs_paths"]) == DISPOSABLE_TMPFS_PATHS,
            "runtime path drift")
    branches = {}
    for side in ("left", "right"):
        root, trace = _sealed_history(ws, side, manifest)
        require(root == pv[f"{side}_root_sha256"], f"{side}: boot root binding mismatch")
        require(digest(encode(trace)) == pv["trace_sha256s"][side], f"{side}: boot trace mismatch")
        branches[side] = (root, trace)
    left, right = branches["left"], branches["right"]
    merge_roots(store, manifest, left[0], right[0], left[1], right[1], {}, expected_root=merged_sha)

    # Independent read-only check verifying exact parent lineage!
    chk = verify_root(store, merged_sha, expected_parent=base_sha, check_parent=True, verify_chunk_bytes=True)
    return {
        "preflight_passed": True,
        "system_root_sha256": sr["sha256"],
        "merged_root_sha256": merged_sha,
        "base_root_sha256": base_sha,
        "file_count": chk.file_count,
        "dir_count": chk.dir_count,
    }
