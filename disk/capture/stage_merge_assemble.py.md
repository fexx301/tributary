# stage_merge_assemble.py

Source recorded for the isolated Virtax run. Read only. The lab controller clears all existing machines on its cluster and the guest helpers write disposable block devices. The offline replay checks these source bytes and never runs them.

````python
#!/usr/bin/env python3
"""Controller-side (ctl, root) edit-script-free v2 merger, standalone 64 MiB ext4 root assembler,
lossless delta archiver, and quarantine promoter for M10.3.

Receives ONLY sealed branch volumes (`left.vol`, `right.vol`) plus `base_v2.vol` — ZERO edit scripts!
Runs as root on ctl so real UID/GID ownership (101:201, 102:202, 0:0) is applied and verified in ext4.
"""
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import pwd
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal
from machine.m10.assemble import assemble_boot_image, verify_runtime_template
from machine.m10.ext4_inspect import BLOCK_SIZE, IMAGE_SIZE
from v2.branch import atomic_write_json, merge_workspace_quarantine, promote_quarantine

VOL_SIZE = 64 << 20
VOL_MAGIC = b"TRIBV2VL"

CHROOT_SMOKE_HELPER = r'''
import json, os, pathlib, subprocess, sys
cfg = json.loads(sys.argv[1])
mnt = pathlib.Path(cfg["mnt"])
mnt.mkdir(parents=True, exist_ok=True)
subprocess.run(["mount", "--make-rprivate", "/"], check=True)
subprocess.run(["mount", "-o", "loop", cfg["img"], str(mnt)], check=True)
subprocess.run(["mount", "-t", "proc", "proc", str(mnt / "proc")], check=True)
subprocess.run(["mount", "-t", "sysfs", "sysfs", str(mnt / "sys")], check=True)
os.chroot(str(mnt))
os.chdir("/")
p = subprocess.run(["/box", "selftest-once"], capture_output=True, text=True)
print("SMOKE_META_BEGIN")
print(json.dumps({"returncode": p.returncode, "stdout": p.stdout, "stderr": p.stderr}))
print("SMOKE_META_END")
'''


def write_delta(base_bytes: bytes, target_bytes: bytes, out_xz: Path) -> None:
    assert len(base_bytes) == len(target_bytes) == IMAGE_SIZE
    log = bytearray()
    for i in range(0, IMAGE_SIZE, BLOCK_SIZE):
        if target_bytes[i : i + BLOCK_SIZE] != base_bytes[i : i + BLOCK_SIZE]:
            log.extend(struct.pack("<I", i // BLOCK_SIZE))
            log.extend(target_bytes[i : i + BLOCK_SIZE])
    out_xz.write_bytes(lzma.compress(bytes(log), preset=2))


def run_local_chroot_smoke(img_path: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="m10-smoke-") as td:
        td_p = Path(td)
        img_copy = td_p / "boot_copy.img"
        shutil.copy2(img_path, img_copy)
        cfg = {"img": str(img_copy), "mnt": str(td_p / "mnt")}
        proc = subprocess.run(
            ["unshare", "--mount", "--pid", "--fork", sys.executable, "-B", "-c", CHROOT_SMOKE_HELPER, json.dumps(cfg)],
            capture_output=True, text=True, check=True,
        )
        out = proc.stdout
        meta = json.loads(out[out.index("SMOKE_META_BEGIN\n") + 17 : out.index("\nSMOKE_META_END")])
        so = meta["stdout"]
        boot_rec = json.loads(so[so.index("M10_BOOT_RECORD_BEGIN\n") + 22 : so.index("\nM10_BOOT_RECORD_END")])
        return {"returncode": meta["returncode"], "boot_record": boot_rec}


def _chown_disklab(path: Path) -> None:
    try:
        pw = pwd.getpwnam("disklab")
    except KeyError:
        return
    if path.is_file():
        os.chown(path, pw.pw_uid, pw.pw_gid)
    elif path.is_dir():
        for root, dirs, files in os.walk(path):
            os.chown(root, pw.pw_uid, pw.pw_gid)
            for d in dirs:
                os.chown(os.path.join(root, d), pw.pw_uid, pw.pw_gid)
            for f in files:
                os.chown(os.path.join(root, f), pw.pw_uid, pw.pw_gid)


def unpack_volume(vol_path: Path, dst: Path) -> None:
    raw = vol_path.read_bytes()
    assert len(raw) == VOL_SIZE and raw[:8] == VOL_MAGIC, f"bad v2 volume: {vol_path}"
    ln = struct.unpack(">Q", raw[8:16])[0]
    want = raw[16:48]
    payload = raw[48 : 48 + ln]
    assert hashlib.sha256(payload).digest() == want, f"corrupt volume payload: {vol_path}"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tf:
        for m in tf.getmembers():
            assert not m.name.startswith("/") and ".." not in Path(m.name).parts
        tf.extractall(dst)


def merge_stores(src: Path, dst: Path) -> None:
    for p in src.rglob("*"):
        if p.is_file():
            rel = p.relative_to(src)
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copy2(p, target)
            else:
                assert target.read_bytes() == p.read_bytes(), f"store content mismatch at {rel}"


def cmd_merge_case(argv: list[str]) -> dict:
    ws_name, folder_s, run_id, run_nonce, tmpl_dir_s, expected_tmpl_sha, base_img_cache_s = argv
    folder = Path(folder_s).resolve()
    tmpl_dir = Path(tmpl_dir_s).resolve()
    ev_dir = ROOT_DIR / "evidence"
    ws_dir = ev_dir / "workspaces" / ws_name
    base_img_cache = Path(base_img_cache_s).resolve()

    verify_runtime_template(tmpl_dir, expected_sha=expected_tmpl_sha)

    if ws_dir.exists():
        shutil.rmtree(ws_dir)
    unpack_volume(ROOT_DIR / "base_v2.vol", ws_dir)

    # Combine sealed left and right volumes strictly without any edit scripts!
    with tempfile.TemporaryDirectory(prefix=f"m10-combine-{ws_name}-") as td:
        td_p = Path(td)
        for side in ("left", "right"):
            side_dir = td_p / side
            unpack_volume(folder / f"{side}.vol", side_dir)
            merge_stores(side_dir / "store", ws_dir / "store")
            for fname in (f"{side}.session.json", f"{side}.trace.json", f"{side}_root.txt"):
                shutil.copy2(side_dir / fname, ws_dir / fname)
            if side == "left":
                shutil.copy2(side_dir / "manifest.json", ws_dir / "manifest.json")
            else:
                assert (side_dir / "manifest.json").read_bytes() == (ws_dir / "manifest.json").read_bytes(), "branch manifest mismatch"

    if ws_name == "conflict":
        try:
            merge_workspace_quarantine(ws_dir, "cand")
            raise AssertionError("conflict unexpectedly accepted!")
        except Refusal as exc:
            _chown_disklab(ws_dir)
            return {"workspace": ws_name, "storage_verdict": "refused", "reason": str(exc)}

    q_meta = merge_workspace_quarantine(ws_dir, "cand")
    assembled = {}

    if ws_name == "arithmetic":
        roles = (
            ("arithmetic_base", "base"),
            ("arithmetic_left", "left"),
            ("arithmetic_right", "right"),
            ("arithmetic_merged", "merged"),
        )
        base_raw = None
        for cid, role in roles:
            img_p = folder / f"{cid}.img"
            asm = assemble_boot_image(
                ws_dir, tmpl_dir, img_p,
                run_id=run_id, run_nonce=run_nonce, case_id=cid, role=role,
                expected_template_sha256=expected_tmpl_sha,
            )
            raw = img_p.read_bytes()
            if cid == "arithmetic_base":
                base_raw = raw
                base_img_cache.write_bytes(raw)
                (ev_dir / "base_img.xz").write_bytes(lzma.compress(raw, preset=3))
                _chown_disklab(ev_dir / "base_img.xz")
            else:
                delta_p = ev_dir / f"{cid}.delta.xz"
                write_delta(base_raw, raw, delta_p)
                _chown_disklab(delta_p)
            _chown_disklab(img_p)
            assembled[cid] = {k: v for k, v in asm.items() if k != "inventory"}
    elif ws_name == "unseen":
        cid = "unseen_merged"
        img_p = folder / f"{cid}.img"
        asm = assemble_boot_image(
            ws_dir, tmpl_dir, img_p,
            run_id=run_id, run_nonce=run_nonce, case_id=cid, role="merged",
            expected_template_sha256=expected_tmpl_sha,
        )
        assert "srv/app/obsolete.txt" not in asm["inventory"], "deleted file leaked into ext4!"
        base_raw = base_img_cache.read_bytes()
        delta_p = ev_dir / f"{cid}.delta.xz"
        write_delta(base_raw, img_p.read_bytes(), delta_p)
        _chown_disklab(delta_p)
        _chown_disklab(img_p)
        assembled[cid] = {k: v for k, v in asm.items() if k != "inventory"}
    elif ws_name == "mismatch":
        # Prove each branch is individually valid before shipping the merged mismatch image!
        single_controls = {}
        with tempfile.TemporaryDirectory(prefix="m10-mis-ctrl-") as ctd:
            for side, exp_val in (("left", 12), ("right", 0)):
                s_img = Path(ctd) / f"mismatch_{side}.img"
                assemble_boot_image(
                    ws_dir, tmpl_dir, s_img,
                    run_id=run_id, run_nonce=run_nonce, case_id=f"mismatch_{side}", role=side,
                    expected_template_sha256=expected_tmpl_sha,
                )
                sm = run_local_chroot_smoke(s_img)
                assert sm["returncode"] == 0 and sm["boot_record"]["app_ok"] is True
                assert sm["boot_record"]["app_result"]["result"] == exp_val
                single_controls[side] = exp_val

        cid = "mismatch_merged"
        img_p = folder / f"{cid}.img"
        asm = assemble_boot_image(
            ws_dir, tmpl_dir, img_p,
            run_id=run_id, run_nonce=run_nonce, case_id=cid, role="merged",
            expected_template_sha256=expected_tmpl_sha,
        )
        base_raw = base_img_cache.read_bytes()
        delta_p = ev_dir / f"{cid}.delta.xz"
        write_delta(base_raw, img_p.read_bytes(), delta_p)
        _chown_disklab(delta_p)
        _chown_disklab(img_p)
        assembled[cid] = {k: v for k, v in asm.items() if k != "inventory"}
        assembled["single_branch_controls_valid"] = single_controls
    else:
        raise ValueError(f"unknown workspace: {ws_name}")

    _chown_disklab(ws_dir)
    return {
        "workspace": ws_name,
        "storage_verdict": "accepted",
        "merged_root_sha256": q_meta["merged_root_sha256"],
        "assembled": assembled,
    }


def cmd_promote_case(argv: list[str]) -> dict:
    ws_name, case_id, expected_root_sha, app_verdict_json, asm_json = argv
    ev_dir = ROOT_DIR / "evidence"
    ws_dir = ev_dir / "workspaces" / ws_name
    app_verdict = json.loads(app_verdict_json)
    asm = json.loads(asm_json)

    res = promote_quarantine(ws_dir, "cand", expected_root_sha, app_verdict)
    active_p = ev_dir / "active_promoted.json"
    if res["promotion_verdict"] == "promoted":
        atomic_write_json(active_p, {
            "active_case": case_id,
            "image_sha256": asm["image_sha256"],
            "v2_root_sha256": asm["v2_root_sha256"],
            "fs_uuid": asm["fs_uuid"],
        })
        _chown_disklab(active_p)
    _chown_disklab(ws_dir)
    active_case = json.loads(active_p.read_text())["active_case"] if active_p.is_file() else None
    return {
        "promotion_verdict": res["promotion_verdict"],
        "active_case": active_case,
    }


def main() -> int:
    op = sys.argv[1]
    if op == "merge-case":
        out = cmd_merge_case(sys.argv[2:])
    elif op == "promote-case":
        out = cmd_promote_case(sys.argv[2:])
    else:
        raise ValueError(f"unknown op: {op}")
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
````
