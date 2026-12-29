# M12 · stage_merge.py

Source from a disposable lab. The drivers use dedicated scratch devices and manage machines on their cluster. The offline replay checks these bytes without running this code.

````python
#!/usr/bin/env python3
"""Isolated format-blind merger helper & M12 v1 base image builder (`tdisk-m12liv`).

Receives ONLY sealed 64 MiB images, manifests, and native receipts — ZERO edit scripts!
Uses unmodified `stable/combiner.py` for storage merge decisions, and verifies that no branch
mutated the runtime slot (`srv/app/eval`) or immutable header blocks (`0..15`).
"""
from __future__ import annotations

import json
import lzma
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from device import BLOCK, require
from merge import digest, encode, load, read_file
from stable import layout
from stable.recorder import StableVolume
from kernel.m11.tools.codec import encode_block_delta
from kernel.m11.tools.controller import run_three_comparisons


def make_base(eval_bin: Path, out_img: Path, out_xz: Path) -> dict:
    eval_bytes = eval_bin.read_bytes()
    require(len(eval_bytes) <= layout.MAX_PAYLOAD_BYTES, f"eval too large: {len(eval_bytes)}")
    img = layout.init_image()
    vol = StableVolume(img, tracked=False)
    vol.write_file("srv/app/eval", eval_bytes, mode=0o755, uid=0, gid=0)
    vol.write_file("srv/app/manifest.txt", b"module=calc\n", mode=0o644, uid=101, gid=201)
    vol.write_file("srv/app/calc.expr", b"x * f\n", mode=0o644, uid=101, gid=201)
    vol.write_file("srv/app/obsolete.txt", b"obsolete-before-unseen\n", mode=0o644, uid=101, gid=201)
    vol.write_file("etc/tributary/factor.conf", b"input=6\nfactor=2\nlabel=m12_base\n", mode=0o640, uid=102, gid=202)
    vol.write_file("app/duty_a.txt", b"1\n", mode=0o644, uid=0, gid=0)
    vol.write_file("app/duty_b.txt", b"1\n", mode=0o644, uid=0, gid=0)
    cat = layout.validate_image(img)
    raw = bytes(img)
    out_img.write_bytes(raw)
    out_xz.parent.mkdir(parents=True, exist_ok=True)
    out_xz.write_bytes(lzma.compress(raw, preset=6))
    return {
        "base_sha256": digest(raw),
        "eval_sha256": digest(eval_bytes),
        "eval_size": len(eval_bytes),
        "slots": {name: e.slot for name, e in sorted(cat.files.items())},
    }


def check_unseen_slots(mod_name: str, cfg_name: str) -> dict:
    base_slots = {
        layout.slot_for_name(p): p
        for p in (
            "srv/app/eval",
            "srv/app/manifest.txt",
            "srv/app/calc.expr",
            "srv/app/obsolete.txt",
            "etc/tributary/factor.conf",
            "app/duty_a.txt",
            "app/duty_b.txt",
        )
    }
    sm = layout.slot_for_name(f"srv/app/{mod_name}.expr")
    sc = layout.slot_for_name(f"etc/tributary/{cfg_name}")
    ok = (sm not in base_slots) and (sc not in base_slots) and (sm != sc)
    return {"ok": ok, "mod_slot": sm, "cfg_slot": sc, "mod_collides": base_slots.get(sm), "cfg_collides": base_slots.get(sc)}


def _check_runtime_blocks_unmodified(base_bytes: bytes, branch_bytes: bytes, label: str) -> None:
    eval_slot = layout.slot_for_name("srv/app/eval")
    s0 = (16 + 16 * eval_slot) * BLOCK
    s1 = s0 + 16 * BLOCK
    require(branch_bytes[: 16 * BLOCK] == base_bytes[: 16 * BLOCK], f"{label}: immutable header modified")
    require(branch_bytes[s0:s1] == base_bytes[s0:s1], f"{label}: runtime slot srv/app/eval unexpectedly written!")


def merge_case(ws_name: str, base_path: Path, folder: Path, ev_ws_dir: Path, drop_right_receipt: bool = False) -> dict:
    base_bytes = read_file(base_path, expected=layout.IMAGE_SIZE)
    left_bytes = read_file(folder / "left.img", expected=layout.IMAGE_SIZE)
    right_bytes = read_file(folder / "right.img", expected=layout.IMAGE_SIZE)
    _check_runtime_blocks_unmodified(base_bytes, left_bytes, f"{ws_name}.left")
    _check_runtime_blocks_unmodified(base_bytes, right_bytes, f"{ws_name}.right")
    manifest = load(folder / "manifest.json")

    ev_ws_dir.mkdir(parents=True, exist_ok=True)
    (ev_ws_dir / "manifest.json").write_bytes(encode(manifest))
    (ev_ws_dir / "left.delta.xz").write_bytes(encode_block_delta(base_bytes, left_bytes))
    (ev_ws_dir / "right.delta.xz").write_bytes(encode_block_delta(base_bytes, right_bytes))

    rec_l = load(folder / "left.receipt.json")
    (ev_ws_dir / "left.receipt.json").write_bytes(encode(rec_l))

    if drop_right_receipt:
        return {
            "workspace": ws_name,
            "storage_verdict": "refused",
            "reason": "missing trace: right",
            "comparisons": {"candidate": {"verdict": "refused", "reason": "missing trace: right"}},
        }

    rec_r = load(folder / "right.receipt.json")
    (ev_ws_dir / "right.receipt.json").write_bytes(encode(rec_r))
    bio_l = load(folder / "left.block_io.json") if (folder / "left.block_io.json").is_file() else None
    bio_r = load(folder / "right.block_io.json") if (folder / "right.block_io.json").is_file() else None

    res = run_three_comparisons(base_bytes, left_bytes, right_bytes, manifest, rec_l, rec_r, bio_l, bio_r)
    cand = res["comparisons"]["candidate"]
    if cand["verdict"] == "accepted":
        merged = res["merged_bytes"]
        assert merged is not None
        _check_runtime_blocks_unmodified(base_bytes, bytes(merged), f"{ws_name}.merged")
        (folder / "merged.img").write_bytes(merged)
        return {
            "workspace": ws_name,
            "storage_verdict": "accepted",
            "merged_sha256": digest(merged),
            "left_sha256": digest(left_bytes),
            "right_sha256": digest(right_bytes),
            "comparisons": res["comparisons"],
        }
    return {
        "workspace": ws_name,
        "storage_verdict": "refused",
        "reason": cand.get("reason", "refused"),
        "comparisons": res["comparisons"],
    }


def main() -> int:
    cmd = sys.argv[1]
    if cmd == "make-base":
        print(json.dumps(make_base(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))))
        return 0
    if cmd == "check-unseen":
        print(json.dumps(check_unseen_slots(sys.argv[2], sys.argv[3])))
        return 0
    if cmd == "merge-case":
        drop_r = (len(sys.argv) > 6 and sys.argv[6] == "--drop-right-receipt")
        print(json.dumps(merge_case(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]), Path(sys.argv[5]), drop_right_receipt=drop_r)))
        return 0
    raise SystemExit(f"unknown cmd: {cmd}")


if __name__ == "__main__":
    raise SystemExit(main())
````
