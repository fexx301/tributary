#!/usr/bin/env python3
"""M10.1 Standalone 64 MiB ext4 root assembler from verified v2 workspace + pinned static runtime template.

Strict guarantees:
  - Accepts ONLY a validated quarantine record, sealed workspace, and pinned runtime template.
  - Recomputes the merge in read-only mode via `merge_roots(..., expected_root=...)` (never mutates store).
  - Validates BOTH branch receipts and all reachable chunks/objects.
  - Replaces `/srv/app` and `/etc/tributary` completely so deleted paths stay deleted.
  - Preserves & verifies file types, dirs, modes, UID/GID, and SHA-256 bytes against the v2 catalog.
  - Runs `e2fsck -fn` AND independent read-only ext4 inspection (`ext4_inspect.Ext4Image`).
  - Embeds `/etc/m10-provenance.json` with run nonce + v2 root digest + template digest + fs_uuid;
    records the final raw 64 MiB image SHA-256 strictly OUTSIDE the image (no self-reference).
  - Atomic staging + fsync + dir fsync: interrupted publication leaves no partial active image.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from merge import digest, encode
from machine.m10.ext4_inspect import Ext4Image, IMAGE_SIZE, sha256_hex
from v2.branch import _sealed_history, atomic_write_json, load_manifest, workspace_lock
from v2.checker import verify_root
from v2.merger import merge_roots
from v2.store import ChunkStore, PROFILE_V2

LUA_VERSION = "5.4.8"
LUA_TARBALL_SHA256 = "4f18ddae154e793e46eeab727c59ef1c0c0c2b744e7b94219710d76f530629ae"
DECLARED_SUBTREES = ("srv/app", "etc/tributary")
SYSTEM_DIRS = ("dev", "etc", "sys", "proc", "mnt", "tmp", "root", "var", "bin", "usr", "run", "srv", "opt", "opt/m10")


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def build_runtime_template(lua_tarball: Path, out_dir: Path, *, cc: str = "musl-gcc") -> dict:
    """Compile static `/box` (C + Lua 5.4.8) and emit a pinned runtime template directory."""
    lua_tarball = Path(lua_tarball).resolve()
    out_dir = Path(out_dir).resolve()
    require(lua_tarball.is_file(), f"missing Lua tarball: {lua_tarball}")
    require(sha256_hex(lua_tarball.read_bytes()) == LUA_TARBALL_SHA256, "Lua 5.4.8 tarball SHA-256 mismatch")

    m10_dir = Path(__file__).resolve().parent
    box_c = m10_dir / "box.c"
    runner_lua = m10_dir / "runner.lua"
    lua_license = m10_dir / "LUA-LICENSE.txt"
    for p in (box_c, runner_lua, lua_license):
        require(p.is_file(), f"missing M10 runtime source: {p}")

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="m10-lua-build-") as td:
        td_p = Path(td)
        with tarfile.open(lua_tarball, "r:gz") as tf:
            for m in tf.getmembers():
                require(not m.name.startswith("/") and ".." not in Path(m.name).parts, f"unsafe tar entry: {m.name}")
            tf.extractall(td_p)
        lua_src = td_p / f"lua-{LUA_VERSION}" / "src"
        require(lua_src.is_dir(), f"missing {lua_src}")
        subprocess.run(
            ["make", "-s", "-j3", "-C", str(lua_src), "liblua.a", f"CC={cc}", "MYCFLAGS=-Os"],
            check=True,
        )
        box_bin = out_dir / "box"
        subprocess.run(
            [cc, "-Os", "-s", "-static", f"-I{lua_src}", str(box_c), str(lua_src / "liblua.a"), "-lm", "-o", str(box_bin)],
            check=True,
        )
        os.chmod(box_bin, 0o755)

    shutil.copy2(runner_lua, out_dir / "runner.lua")
    os.chmod(out_dir / "runner.lua", 0o644)
    shutil.copy2(lua_license, out_dir / "LUA-LICENSE.txt")
    os.chmod(out_dir / "LUA-LICENSE.txt", 0o644)

    box_sha = sha256_hex((out_dir / "box").read_bytes())
    runner_sha = sha256_hex((out_dir / "runner.lua").read_bytes())
    lic_sha = sha256_hex((out_dir / "LUA-LICENSE.txt").read_bytes())
    box_c_sha = sha256_hex(box_c.read_bytes())

    core = {
        "format": "m10-runtime-template-v1",
        "lua_version": LUA_VERSION,
        "lua_tarball_sha256": LUA_TARBALL_SHA256,
        "cc": cc,
        "box_c_sha256": box_c_sha,
        "box_sha256": box_sha,
        "box_size": (out_dir / "box").stat().st_size,
        "runner_sha256": runner_sha,
        "license_sha256": lic_sha,
        "declared_subtrees": list(DECLARED_SUBTREES),
        "system_dirs": list(SYSTEM_DIRS),
    }
    tmpl_sha = digest(encode(core))
    meta = {**core, "runtime_template_sha256": tmpl_sha}
    atomic_write_json(out_dir / "template.json", meta)
    return meta


def verify_runtime_template(template_dir: Path, expected_sha: str | None = None) -> dict:
    """Verify a pinned runtime template directory matches its declared digests."""
    template_dir = Path(template_dir).resolve()
    tpath = template_dir / "template.json"
    require(tpath.is_file(), f"missing template.json in {template_dir}")
    meta = json.loads(tpath.read_text())
    require(meta.get("format") == "m10-runtime-template-v1", "bad runtime template format")

    core = {k: v for k, v in meta.items() if k != "runtime_template_sha256"}
    calc_sha = digest(encode(core))
    require(calc_sha == meta.get("runtime_template_sha256"), "template.json digest mismatch")
    if expected_sha is not None:
        require(calc_sha == expected_sha, f"runtime template digest drift: {calc_sha} != {expected_sha}")

    require(sha256_hex((template_dir / "box").read_bytes()) == meta["box_sha256"], "box binary digest mismatch")
    require(sha256_hex((template_dir / "runner.lua").read_bytes()) == meta["runner_sha256"], "runner.lua digest mismatch")
    require(sha256_hex((template_dir / "LUA-LICENSE.txt").read_bytes()) == meta["license_sha256"], "LUA-LICENSE.txt digest mismatch")
    return meta


def _in_declared_subtree(rel: str) -> bool:
    for sub in DECLARED_SUBTREES:
        if rel == sub or rel.startswith(sub + "/"):
            return True
    return False


def _is_declared_ancestor(rel: str) -> bool:
    for sub in DECLARED_SUBTREES:
        parts = sub.split("/")
        for i in range(1, len(parts)):
            if rel == "/".join(parts[:i]):
                return True
    return False


def _validate_catalog_scope(paths: dict[str, dict]) -> None:
    """Reject any v2 node outside `/srv/app` and `/etc/tributary` (and their parent dirs)."""
    for rel, meta in paths.items():
        if rel == ".":
            continue
        if _in_declared_subtree(rel):
            continue
        if _is_declared_ancestor(rel) and meta["kind"] == "dir":
            continue
        raise Refusal(f"v2 path outside declared subtrees {DECLARED_SUBTREES}: {rel!r}")


def _apply_ownership(path: Path, uid: int, gid: int, is_root: bool) -> None:
    if is_root:
        os.chown(path, uid, gid)
    else:
        cur_u, cur_g = os.getuid(), os.getgid()
        require(
            uid == cur_u and gid == cur_g,
            f"non-root builder cannot apply ownership {uid}:{gid} on {path.name} (running as {cur_u}:{cur_g})",
        )


def assemble_boot_image(
    ws_dir: Path,
    template_dir: Path,
    out_img: Path,
    *,
    run_id: str,
    run_nonce: str,
    case_id: str,
    role: str = "merged",
    quarantine_name: str = "cand",
    expected_template_sha256: str | None = None,
    checkpoint=lambda stage: None,
) -> dict:
    """Assemble a verified standalone 64 MiB ext4 root disk from a sealed v2 workspace."""
    require(role in ("merged", "base", "left", "right"), f"invalid assembly role: {role!r}")
    ws_dir = Path(ws_dir).resolve()
    template_dir = Path(template_dir).resolve()
    out_img = Path(out_img).resolve()
    out_img.parent.mkdir(parents=True, exist_ok=True)

    tmpl = verify_runtime_template(template_dir, expected_sha=expected_template_sha256)
    tmpl_sha = tmpl["runtime_template_sha256"]

    with workspace_lock(ws_dir, exclusive=False):
        manifest = load_manifest(ws_dir)
        require(manifest.get("profile") == PROFILE_V2, "unsupported workspace profile")
        base_sha = manifest["base_root_sha256"]
        store = ChunkStore(ws_dir / "store", chunk_size=manifest["chunk_size"], sync_chunks=False)
        verify_root(store, base_sha, verify_chunk_bytes=True)

        merge_report = {}
        input_traces = {}
        left_root_sha = None
        right_root_sha = None

        if role == "merged":
            q_path = ws_dir / "quarantine" / quarantine_name / "candidate.json"
            require(q_path.is_file(), f"missing quarantine record: {q_path}")
            q_meta = json.loads(q_path.read_text())
            require(q_meta.get("storage_verdict") == "accepted", "quarantine record not accepted")
            cand_sha = q_meta["merged_root_sha256"]

            l_sha, l_tr = _sealed_history(ws_dir, "left", manifest)
            r_sha, r_tr = _sealed_history(ws_dir, "right", manifest)
            l_tr_sha = digest(encode(l_tr))
            r_tr_sha = digest(encode(r_tr))
            require(
                l_sha == q_meta.get("left_root_sha256")
                and r_sha == q_meta.get("right_root_sha256")
                and l_tr_sha == q_meta.get("input_traces", {}).get("left")
                and r_tr_sha == q_meta.get("input_traces", {}).get("right"),
                "stale or mismatched quarantine inputs relative to sealed receipts",
            )
            # Recompute merge strictly read-only via Astra's expected_root gate!
            recomputed = merge_roots(
                store,
                manifest,
                l_sha,
                r_sha,
                l_tr,
                r_tr,
                merge_report,
                verify_chunks=True,
                expected_root=cand_sha,
            )
            require(recomputed == cand_sha, "recomputed merged root mismatch")
            target_root_sha = cand_sha
            left_root_sha = l_sha
            right_root_sha = r_sha
            input_traces = {"left": l_tr_sha, "right": r_tr_sha}
        elif role == "base":
            target_root_sha = base_sha
        else:
            b_sha, b_tr = _sealed_history(ws_dir, role, manifest)
            verify_root(store, b_sha, expected_parent=base_sha, check_parent=True, verify_chunk_bytes=True)
            target_root_sha = b_sha
            input_traces = {role: digest(encode(b_tr))}

        # Independently verify target root snapshot and scope
        check_rep = verify_root(store, target_root_sha, verify_chunk_bytes=True)
        _validate_catalog_scope(check_rep.paths)
        target_root_obj = store.get_root(target_root_sha)

        is_root = (os.geteuid() == 0)
        fs_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"m10:{run_id}:{run_nonce}:{case_id}:{role}:{target_root_sha}"))

        # Build staging directory replacing /srv/app and /etc/tributary completely
        with tempfile.TemporaryDirectory(prefix="m10-stage-tree-") as stage_td:
            stage = Path(stage_td)
            os.chmod(stage, 0o755)
            for d in SYSTEM_DIRS:
                dp = stage / d
                dp.mkdir(parents=True, exist_ok=True)
                os.chmod(dp, 0o1777 if d == "tmp" else 0o755)
                if is_root:
                    os.chown(dp, 0, 0)

            # Install pinned static runtime files outside declared subtrees
            shutil.copy2(template_dir / "box", stage / "box")
            os.chmod(stage / "box", 0o755)
            shutil.copy2(template_dir / "runner.lua", stage / "opt/m10/runner.lua")
            os.chmod(stage / "opt/m10/runner.lua", 0o644)
            shutil.copy2(template_dir / "LUA-LICENSE.txt", stage / "opt/m10/LUA-LICENSE.txt")
            os.chmod(stage / "opt/m10/LUA-LICENSE.txt", 0o644)
            if is_root:
                for rp in ("box", "opt/m10/runner.lua", "opt/m10/LUA-LICENSE.txt"):
                    os.chown(stage / rp, 0, 0)

            # Completely replace declared subtrees from verified v2 catalog (deleted paths stay deleted!)
            for sub in DECLARED_SUBTREES:
                sub_p = stage / sub
                if sub_p.exists():
                    shutil.rmtree(sub_p)

            # Create directories top-down, files, then apply modes & ownership bottom-up
            v2_dirs = [
                (rel, meta)
                for rel, meta in check_rep.paths.items()
                if meta["kind"] == "dir" and _in_declared_subtree(rel)
            ]
            v2_dirs.sort(key=lambda x: (x[0].count("/"), x[0]))
            for rel, _ in v2_dirs:
                (stage / rel).mkdir(parents=True, exist_ok=True)

            v2_files = [
                (rel, meta)
                for rel, meta in sorted(check_rep.paths.items())
                if meta["kind"] == "file" and _in_declared_subtree(rel)
            ]
            for rel, meta in v2_files:
                node = target_root_obj["nodes"][meta["id"]]
                raw = store.read_file_bytes(node["chunks"], node["size"], node["content_sha256"])
                fp = stage / rel
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(raw)
                os.chmod(fp, meta["mode"])
                _apply_ownership(fp, meta["uid"], meta["gid"], is_root)

            for rel, meta in reversed(v2_dirs):
                dp = stage / rel
                os.chmod(dp, meta["mode"])
                _apply_ownership(dp, meta["uid"], meta["gid"], is_root)

            # Embed provenance file (NEVER includes raw disk SHA-256 to avoid self-reference!)
            provenance = {
                "format": "m10-root-provenance-v1",
                "run_id": run_id,
                "run_nonce": run_nonce,
                "case_id": case_id,
                "role": role,
                "v2_root_sha256": target_root_sha,
                "base_root_sha256": base_sha,
                "left_root_sha256": left_root_sha,
                "right_root_sha256": right_root_sha,
                "runtime_template_sha256": tmpl_sha,
                "fs_uuid": fs_uuid,
                "declared_subtrees": list(DECLARED_SUBTREES),
            }
            prov_bytes = encode(provenance)
            prov_sha = digest(prov_bytes)
            prov_path = stage / "etc/m10-provenance.json"
            prov_path.write_bytes(prov_bytes)
            os.chmod(prov_path, 0o644)
            if is_root:
                os.chown(prov_path, 0, 0)

            # Build fresh whole-device 64 MiB ext4 image in a temporary staging file
            fd, tmp_img_str = tempfile.mkstemp(prefix=f".{out_img.name}.", dir=out_img.parent)
            tmp_img = Path(tmp_img_str)
            try:
                os.ftruncate(fd, IMAGE_SIZE)
                os.close(fd)
                checkpoint("before_mkfs")
                subprocess.run(
                    [
                        "mkfs.ext4", "-q", "-F", "-b", "4096",
                        "-U", fs_uuid,
                        "-L", "m10root",
                        "-E", "lazy_itable_init=0,lazy_journal_init=0",
                        "-d", str(stage),
                        str(tmp_img),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
                with open(tmp_img, "r+b") as f:
                    f.flush()
                    os.fsync(f.fileno())
                checkpoint("after_mkfs")

                # Independent Linux e2fsck read-only check
                subprocess.run(["e2fsck", "-fn", str(tmp_img)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

                # Independent pure-Python read-only ext4 inspection!
                raw_img = tmp_img.read_bytes()
                inspected = Ext4Image(raw_img)
                require(inspected.fs_uuid == fs_uuid, f"ext4 UUID mismatch: {inspected.fs_uuid} != {fs_uuid}")
                require(inspected.entries["box"]["sha256"] == tmpl["box_sha256"], "ext4 /box digest mismatch")
                require(inspected.entries["opt/m10/runner.lua"]["sha256"] == tmpl["runner_sha256"], "ext4 runner.lua mismatch")
                require(inspected.entries["opt/m10/LUA-LICENSE.txt"]["sha256"] == tmpl["license_sha256"], "ext4 license mismatch")
                require(inspected.entries["etc/m10-provenance.json"]["sha256"] == prov_sha, "ext4 provenance mismatch")

                # Compare declared subtrees 1-to-1 against verified v2 catalog (including absence of deleted files!)
                ext4_declared = {
                    p: e for p, e in inspected.entries.items() if _in_declared_subtree(p)
                }
                v2_declared = {
                    p: m for p, m in check_rep.paths.items() if _in_declared_subtree(p)
                }
                require(
                    set(ext4_declared) == set(v2_declared),
                    f"ext4 declared path set differs from v2 catalog: extra={sorted(set(ext4_declared)-set(v2_declared))}, missing={sorted(set(v2_declared)-set(ext4_declared))}",
                )
                for rel, vmeta in v2_declared.items():
                    emeta = ext4_declared[rel]
                    require(emeta["kind"] == vmeta["kind"], f"kind mismatch on {rel}")
                    require(emeta["mode"] == vmeta["mode"], f"mode mismatch on {rel}: {oct(emeta['mode'])} != {oct(vmeta['mode'])}")
                    require(emeta["uid"] == vmeta["uid"] and emeta["gid"] == vmeta["gid"],
                            f"uid/gid mismatch on {rel}: {emeta['uid']}:{emeta['gid']} != {vmeta['uid']}:{vmeta['gid']}")
                    if vmeta["kind"] == "file":
                        require(emeta["size"] == vmeta["size"] and emeta["sha256"] == vmeta["content_sha256"],
                                f"content mismatch on {rel}")

                image_sha256 = sha256_hex(raw_img)
                checkpoint("before_publish")
                os.replace(tmp_img, out_img)
                os.chmod(out_img, 0o644)
                _fsync_dir(out_img.parent)
                checkpoint("published")
            except BaseException:
                tmp_img.unlink(missing_ok=True)
                raise

        return {
            "format": "m10-assembly-record-v1",
            "run_id": run_id,
            "run_nonce": run_nonce,
            "case_id": case_id,
            "role": role,
            "image_path": str(out_img),
            "image_size": IMAGE_SIZE,
            "image_sha256": image_sha256,
            "fs_uuid": fs_uuid,
            "v2_root_sha256": target_root_sha,
            "base_root_sha256": base_sha,
            "left_root_sha256": left_root_sha,
            "right_root_sha256": right_root_sha,
            "input_traces": input_traces,
            "runtime_template_sha256": tmpl_sha,
            "provenance_sha256": prov_sha,
            "provenance": provenance,
            "inventory": inspected.summary()["inventory"],
        }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_t = sub.add_parser("build-template")
    p_t.add_argument("--lua-tarball", required=True)
    p_t.add_argument("--out", required=True)
    p_t.add_argument("--cc", default="musl-gcc")

    p_a = sub.add_parser("assemble")
    p_a.add_argument("--workspace", required=True)
    p_a.add_argument("--template", required=True)
    p_a.add_argument("--out", required=True)
    p_a.add_argument("--run-id", required=True)
    p_a.add_argument("--run-nonce", required=True)
    p_a.add_argument("--case-id", required=True)
    p_a.add_argument("--role", default="merged", choices=("merged", "base", "left", "right"))
    p_a.add_argument("--quarantine-name", default="cand")
    p_a.add_argument("--expected-template-sha", default="")
    p_a.add_argument("--record-out", default="")

    args = ap.parse_args(argv)
    if args.cmd == "build-template":
        res = build_runtime_template(Path(args.lua_tarball), Path(args.out), cc=args.cc)
        print(json.dumps(res, indent=2))
        return 0
    res = assemble_boot_image(
        Path(args.workspace),
        Path(args.template),
        Path(args.out),
        run_id=args.run_id,
        run_nonce=args.run_nonce,
        case_id=args.case_id,
        role=args.role,
        quarantine_name=args.quarantine_name,
        expected_template_sha256=args.expected_template_sha or None,
    )
    if args.record_out:
        atomic_write_json(Path(args.record_out), res)
    print(json.dumps({k: v for k, v in res.items() if k != "inventory"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
