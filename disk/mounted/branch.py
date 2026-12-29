"""Branch session lifecycle, workspace locking, crash-safe sealing, and quarantine/promotion.

Works strictly on top of unmodified v1 stable/{layout,combiner,recorder,cli}.py.
"""
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from merge import digest, encode, load, read_file, rename_new
from stable import cli as v1_cli
from stable import combiner, layout
from stable.recorder import StableVolume

POLICY_FILENAME = "mount_policy.json"
POLICY_VERSION = 1


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_install(path: Path, data: bytes | bytearray, prefix: str = ".mounted-") -> None:
    """Write temp file beside `path`, fsync it, atomic replace, fsync parent dir."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=prefix, dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            require(f.write(data) == len(data), f"short write installing {path.name}")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def normalize_declared_dirs(dirs: list[str] | tuple[str, ...] | None) -> list[str]:
    """Validate and canonicalize immutable declared directories (always includes root '')."""
    out = {""}
    for raw in dirs or ():
        require(type(raw) is str, f"declared dir must be string: {raw!r}")
        if raw == "" or raw == ".":
            out.add("")
            continue
        layout.validate_name(raw)
        # Include every ancestor directory explicitly so traversal is deterministic
        parts = raw.split("/")
        cur = parts[0]
        out.add(cur)
        for p in parts[1:]:
            cur = f"{cur}/{p}"
            out.add(cur)
    return sorted(out)


def check_dirs_against_catalog(dirs: list[str], cat: layout.ImageCatalog) -> None:
    """Reject file/directory conflicts and files outside declared directories."""
    dir_set = set(dirs)
    for fname in cat.files:
        require(fname not in dir_set, f"file/directory conflict: {fname!r} is both file and declared directory")
        parent = fname.rsplit("/", 1)[0] if "/" in fname else ""
        require(
            parent in dir_set,
            f"file {fname!r} resides in undeclared directory {parent!r} (declared: {dirs})",
        )


def init_workspace(
    base_image: Path,
    workspace: Path,
    dirs: list[str] | tuple[str, ...] | None = None,
    manifest: dict | None = None,
) -> dict:
    """Fork a base v1 stable image into a new workspace with bound immutable directory policy."""
    base_bytes = read_file(base_image, expected=layout.IMAGE_SIZE)
    cat = layout.validate_image(base_bytes)
    declared = normalize_declared_dirs(dirs)
    check_dirs_against_catalog(declared, cat)

    ws = Path(workspace)
    require(not os.path.lexists(ws), f"workspace already exists: {ws}")
    ws.mkdir(mode=0o700)

    if manifest is None:
        manifest = v1_cli.build_manifest(base_bytes)
    else:
        combiner.manifest_ok(manifest)
        require(manifest["base_sha256"] == digest(base_bytes), "supplied manifest disagrees with base image")

    for name in ("base.img", "left.img", "right.img"):
        atomic_install(ws / name, base_bytes, prefix=".init-")

    m_bytes = encode(manifest)
    m_sha = digest(m_bytes)
    atomic_install(ws / "manifest.json", m_bytes, prefix=".init-")

    policy = {
        "version": POLICY_VERSION,
        "manifest_sha256": m_sha,
        "dirs": declared,
    }
    atomic_install(ws / POLICY_FILENAME, encode(policy), prefix=".init-")

    for side in ("left", "right"):
        vol = StableVolume(bytearray(base_bytes), tracked=True)
        tr = vol.build_trace(manifest, side, base_bytes)
        atomic_install(ws / f"{side}.trace.json", encode(tr), prefix=".init-")

    return {
        "status": "forked",
        "workspace": str(ws),
        "lineage": manifest["lineage"],
        "points": manifest["points"],
        "manifest_sha256": m_sha,
        "dirs": declared,
    }


def load_policy(workspace: Path, manifest: dict) -> list[str]:
    ws = Path(workspace)
    policy_path = ws / POLICY_FILENAME
    if not policy_path.exists():
        # Compatibility with workspaces forked via stable/cli.py (root dir only)
        return [""]
    pol = load(policy_path)
    require(type(pol) is dict and set(pol) == {"version", "manifest_sha256", "dirs"}, "invalid mount_policy.json")
    require(pol["version"] == POLICY_VERSION, f"unsupported mount_policy version {pol['version']!r}")
    require(pol["manifest_sha256"] == digest(encode(manifest)), "mount_policy.json manifest digest mismatch")
    dirs = normalize_declared_dirs(pol["dirs"])
    require(dirs == pol["dirs"], "non-canonical dirs list in mount_policy.json")
    return dirs


def clone_workspace_for_side(src_workspace: Path, dst_workspace: Path) -> dict:
    """Clone an identical base/manifest/policy workspace for concurrent isolated mounting."""
    src = Path(src_workspace)
    dst = Path(dst_workspace)
    require(not os.path.lexists(dst), f"destination workspace exists: {dst}")
    manifest = load(src / "manifest.json")
    base_bytes = read_file(src / "base.img", expected=layout.IMAGE_SIZE)
    dirs = load_policy(src, manifest)
    dst.mkdir(mode=0o700)
    for fname in ("base.img", "left.img", "right.img", "manifest.json", "left.trace.json", "right.trace.json"):
        shutil.copyfile(src / fname, dst / fname)
    if (src / POLICY_FILENAME).exists():
        shutil.copyfile(src / POLICY_FILENAME, dst / POLICY_FILENAME)
    _fsync_dir(dst)
    return {"workspace": str(dst), "manifest_sha256": digest(encode(manifest)), "dirs": dirs}


def collect_concurrent_branches(ws_left: Path, ws_right: Path, combined_ws: Path) -> dict:
    """Collect left from ws_left and right from ws_right after verifying identical base and manifest."""
    ws_l, ws_r, dst = Path(ws_left), Path(ws_right), Path(combined_ws)
    require(not os.path.lexists(dst), f"combined workspace exists: {dst}")
    m_l = load(ws_l / "manifest.json")
    m_r = load(ws_r / "manifest.json")
    require(encode(m_l) == encode(m_r), "concurrent workspaces have different manifests")
    base_l = read_file(ws_l / "base.img", expected=layout.IMAGE_SIZE)
    base_r = read_file(ws_r / "base.img", expected=layout.IMAGE_SIZE)
    require(base_l == base_r, "concurrent workspaces have different base images")
    dirs_l = load_policy(ws_l, m_l)
    dirs_r = load_policy(ws_r, m_r)
    require(dirs_l == dirs_r, "concurrent workspaces have different declared directories")

    dst.mkdir(mode=0o700)
    atomic_install(dst / "base.img", base_l)
    atomic_install(dst / "manifest.json", encode(m_l))
    atomic_install(
        dst / POLICY_FILENAME,
        encode({"version": POLICY_VERSION, "manifest_sha256": digest(encode(m_l)), "dirs": dirs_l}),
    )
    for side, src in (("left", ws_l), ("right", ws_r)):
        img = read_file(src / f"{side}.img", expected=layout.IMAGE_SIZE)
        tr = load(src / f"{side}.trace.json")
        atomic_install(dst / f"{side}.img", img)
        atomic_install(dst / f"{side}.trace.json", encode(tr))
    return {"workspace": str(dst), "lineage": m_l["lineage"], "manifest_sha256": digest(encode(m_l))}


class BranchSession:
    """Manages one branch mount session with workspace flock, staging image, and crash-safe sealing."""

    def __init__(
        self,
        workspace: Path,
        side: str,
        readonly: bool = False,
        nonblocking_lock: bool = True,
    ):
        require(side in ("left", "right"), f"invalid branch side: {side!r}")
        self.workspace = Path(workspace).resolve()
        self.side = side
        self.readonly = readonly
        self.nonblocking_lock = nonblocking_lock
        self._lock_fd: int | None = None
        self._staging_file = None
        self.staging_path = self.workspace / f".staging-{side}.img"
        self.session_meta_path = self.workspace / f".session-{side}.json"
        self.img_path = self.workspace / f"{side}.img"
        self.trace_path = self.workspace / f"{side}.trace.json"
        self.manifest: dict = {}
        self.manifest_sha256: str = ""
        self.dirs: list[str] = [""]
        self.prior_trace: dict = {}
        self.tracking_mode: str = "tracked"
        self.volume: StableVolume | None = None
        self.rejected_ops: list[dict] = []
        self.fuse_options: dict = {}
        self.sealed: bool = False
        self.aborted: bool = False

    def open(self, fuse_options: dict | None = None) -> StableVolume:
        """Lock workspace, validate prior state, persist incomplete marker, open durable staging file."""
        self.fuse_options = dict(fuse_options or {})
        self._lock_fd = os.open(self.workspace, os.O_DIRECTORY | os.O_RDONLY)
        lock_flags = fcntl.LOCK_EX
        if self.nonblocking_lock:
            lock_flags |= fcntl.LOCK_NB
        try:
            fcntl.flock(self._lock_fd, lock_flags)
        except BlockingIOError:
            os.close(self._lock_fd)
            self._lock_fd = None
            raise Refusal(f"workspace busy: another mount or CLI operation holds the lock on {self.workspace}")

        try:
            self.manifest = load(self.workspace / "manifest.json")
            total, _, partitions = combiner.manifest_ok(self.manifest)
            require(self.manifest["size"] == layout.IMAGE_SIZE, "wrong stable volume geometry")
            require(self.manifest["immutable_blocks"] == [[0, layout.HEADER_BLOCKS]], "invalid immutable header range")
            self.manifest_sha256 = digest(encode(self.manifest))
            base_bytes = read_file(self.workspace / "base.img", expected=layout.IMAGE_SIZE)
            require(digest(base_bytes) == self.manifest["base_sha256"], "wrong or stale base image")
            self.dirs = load_policy(self.workspace, self.manifest)

            branch_bytes = read_file(self.img_path, expected=layout.IMAGE_SIZE)
            self.prior_trace = load(self.trace_path)
            # Refuse incomplete, untracked, stale, or mismatched prior branch history!
            prior_reads, prior_writes = combiner.trace_ok(
                self.prior_trace,
                self.manifest,
                self.manifest_sha256,
                self.side,
                total,
                digest(branch_bytes),
            )
            cat = layout.validate_image(branch_bytes)
            check_dirs_against_catalog(self.dirs, cat)

            self.tracking_mode = "partitioned" if partitions is not None else "tracked"

            # Create durable staging image
            atomic_install(self.staging_path, branch_bytes, prefix=f".stage-{self.side}-")

            # CRITICAL: Persist incomplete marker BEFORE exposing the mount!
            # Even for a read-only branch session, an interrupted session must refuse merge.
            incomplete_trace = dict(self.prior_trace, complete=False)
            atomic_install(self.trace_path, encode(incomplete_trace), prefix=f".mark-{self.side}-")

            diag = {
                "status": "active",
                "side": self.side,
                "readonly": self.readonly,
                "pid": os.getpid(),
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "manifest_sha256": self.manifest_sha256,
                "prior_image_sha256": digest(branch_bytes),
                "dirs": self.dirs,
                "fuse_options": self.fuse_options,
            }
            atomic_install(self.session_meta_path, encode(diag), prefix=f".sess-{self.side}-")

            mode = "rb" if self.readonly else "r+b"
            self._staging_file = open(self.staging_path, mode, buffering=0)
            vol = StableVolume(self._staging_file, tracked=True)
            vol.reads.update(prior_reads)
            vol.writes.update(prior_writes)
            vol.deleted_history.extend(self.prior_trace["deleted_history"])
            self.volume = vol
            return vol
        except Exception:
            self._cleanup_on_open_failure()
            raise

    def _cleanup_on_open_failure(self):
        if self._staging_file is not None:
            try:
                self._staging_file.close()
            except OSError:
                pass
            self._staging_file = None
        if self._lock_fd is not None:
            try:
                os.close(self._lock_fd)
            except OSError:
                pass
            self._lock_fd = None

    def fsync_staging(self) -> None:
        """Flush staging file to disk so acknowledged fsync is truly durable."""
        require(self._staging_file is not None, "staging file not open")
        self._staging_file.flush()
        os.fsync(self._staging_file.fileno())

    def record_rejection(self, op: str, detail: dict) -> None:
        self.rejected_ops.append({"op": op, **detail})

    def seal(self, checkpoint=lambda stage: None) -> dict:
        """Flush staging image, reopen, validate, install branch image, then install bound trace LAST."""
        require(self.volume is not None and self._staging_file is not None, "session not open")
        require(not self.sealed and not self.aborted, "session already closed")
        try:
            checkpoint("staging")
            if not self.readonly:
                self.fsync_staging()
            checkpoint("fsync")
            self._staging_file.close()
            self._staging_file = None

            # Reopen staging image from disk and validate every byte
            staged_bytes = read_file(self.staging_path, expected=layout.IMAGE_SIZE)
            cat = layout.validate_image(staged_bytes)
            check_dirs_against_catalog(self.dirs, cat)

            # Confirm base & manifest remained intact
            base_bytes = read_file(self.workspace / "base.img", expected=layout.IMAGE_SIZE)
            require(digest(base_bytes) == self.manifest["base_sha256"], "base image mutated during session")
            require(
                digest(encode(load(self.workspace / "manifest.json"))) == self.manifest_sha256,
                "manifest mutated during session",
            )

            new_sha = digest(staged_bytes)
            if self.readonly:
                require(new_sha == self.prior_trace["image_sha256"], "read-only session modified staging image")

            checkpoint("before_image_install")
            if not self.readonly:
                atomic_install(self.img_path, staged_bytes, prefix=f".seal-{self.side}-")
            checkpoint("after_image_install")

            # Verify installed image on disk matches before writing complete trace
            installed_bytes = read_file(self.img_path, expected=layout.IMAGE_SIZE)
            require(digest(installed_bytes) == new_sha, "installed branch image readback mismatch")

            final_trace = self.volume.build_trace(
                self.manifest,
                self.side,
                installed_bytes,
                tracking_mode=self.tracking_mode,
            )
            checkpoint("before_trace_install")
            atomic_install(self.trace_path, encode(final_trace), prefix=f".trace-{self.side}-")
            checkpoint("sealed")

            summary = {
                "status": "sealed",
                "side": self.side,
                "readonly": self.readonly,
                "manifest_sha256": self.manifest_sha256,
                "image_sha256": new_sha,
                "reads_count": len(self.volume.reads),
                "writes_count": len(self.volume.writes),
                "deleted_history_count": len(self.volume.deleted_history),
                "rejected_ops": list(self.rejected_ops),
                "fuse_options": dict(self.fuse_options),
                "sealed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            atomic_install(self.session_meta_path, encode(summary), prefix=f".sess-{self.side}-")
            self.staging_path.unlink(missing_ok=True)
            _fsync_dir(self.workspace)
            self.sealed = True
            return summary
        finally:
            if self._staging_file is not None:
                try:
                    self._staging_file.close()
                except OSError:
                    pass
                self._staging_file = None
            if self._lock_fd is not None:
                try:
                    os.close(self._lock_fd)
                except OSError:
                    pass
                self._lock_fd = None

    def abort(self, reason: str) -> dict:
        """Mark session failed and retain diagnostic artifacts; trace remains complete=False."""
        self.aborted = True
        if self._staging_file is not None:
            try:
                self._staging_file.close()
            except OSError:
                pass
            self._staging_file = None
        diag = {
            "status": "aborted",
            "side": self.side,
            "reason": reason,
            "rejected_ops": list(self.rejected_ops),
            "fuse_options": dict(self.fuse_options),
            "aborted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        try:
            atomic_install(self.session_meta_path, encode(diag), prefix=f".sess-{self.side}-")
        except OSError:
            pass
        if self._lock_fd is not None:
            try:
                os.close(self._lock_fd)
            except OSError:
                pass
            self._lock_fd = None
        return diag


def merge_to_quarantine(workspace: Path, quarantine_path: Path) -> dict:
    """Invoke unmodified v1 format-blind combiner into a fresh quarantine image path."""
    ws = Path(workspace)
    qpath = Path(quarantine_path)
    qpath.parent.mkdir(parents=True, exist_ok=True)
    report: dict = {}
    lock_fd = os.open(ws, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_SH)
        try:
            combiner.merge_folder(ws, qpath, report, validator=layout.validate_image)
            # Re-verify immediately using unmodified v1 verify_folder
            verify_report: dict = {}
            combiner.verify_folder(ws, qpath, verify_report, validator=layout.validate_image)
            require(verify_report["sha256"] == report["sha256"], "quarantine verify digest mismatch")
            report["verified"] = True
            report["quarantine_path"] = str(qpath)
            report["promotion_verdict"] = "quarantined"
            report["status"] = "quarantined"
        except Refusal as exc:
            report["status"] = "refused"
            report["storage_verdict"] = "refused"
            report["application_verdict"] = "unchecked"
            report["promotion_verdict"] = "refused"
            report["reason"] = str(exc)
            if report.get("conflicts"):
                try:
                    b = read_file(ws / "base.img", expected=layout.IMAGE_SIZE)
                    l = read_file(ws / "left.img", expected=layout.IMAGE_SIZE)
                    r = read_file(ws / "right.img", expected=layout.IMAGE_SIZE)
                    report["conflict_details"] = layout.explain_block_conflicts(b, l, r, report["conflicts"])
                except Exception:
                    pass
    finally:
        os.close(lock_fd)
    return report


def promote_quarantined(quarantine_path: Path, expected_sha256: str, destination: Path) -> dict:
    """Atomically promote an exact checked quarantine digest without clobbering."""
    qpath, dst = Path(quarantine_path), Path(destination)
    require(not os.path.lexists(dst), f"promotion target already exists: {dst}")
    raw = read_file(qpath, expected=layout.IMAGE_SIZE)
    actual_sha = digest(raw)
    require(actual_sha == expected_sha256, f"quarantine digest drifted: {actual_sha} != {expected_sha256}")
    layout.validate_image(raw)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".promote-", dir=dst.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            require(f.write(raw) == len(raw), "short write during promotion")
            f.flush()
            os.fsync(f.fileno())
        reopened = read_file(tmp, expected=layout.IMAGE_SIZE)
        require(digest(reopened) == expected_sha256, "promotion readback mismatch")
        rename_new(tmp, dst)
        _fsync_dir(dst.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return {"status": "promoted", "sha256": expected_sha256, "destination": str(dst)}
