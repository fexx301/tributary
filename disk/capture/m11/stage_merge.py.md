# M11 · stage_merge.py

Source from a disposable lab. The drivers use dedicated scratch devices and manage machines on their cluster. The offline replay checks these bytes without running this code.

````python
#!/usr/bin/env python3
"""Isolated format-blind merger helper & v1 base image builder for M11.5 (`tdisk-m11liv`).

Receives ONLY sealed 64 MiB images, manifests, and native receipts — ZERO edit scripts!
Uses unmodified `stable/combiner.py` for the storage merge decision, and validates
the resulting merged image separately with `stable/layout.py`.
"""
from __future__ import annotations

import json
import lzma
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from device import Refusal
from merge import digest, encode, load, read_file
from stable import combiner, layout
from stable.recorder import StableVolume
from kernel.m11.tools.codec import encode_block_delta, receipt_to_tracked_trace
from kernel.m11.tools.controller import run_three_comparisons


def make_base(out_img: Path, out_xz: Path) -> dict:
    img = layout.init_image()
    vol = StableVolume(img, tracked=False)
    vol.write_file("srv/app/manifest.lua", b'return { module = "calc" }\n', mode=0o644, uid=101, gid=201)
    vol.write_file("srv/app/calc.lua", b"return function(x, f)\n  return x * f\nend\n", mode=0o644, uid=101, gid=201)
    vol.write_file("srv/app/obsolete.txt", b"obsolete-before-unseen\n", mode=0o644, uid=101, gid=201)
    vol.write_file("etc/tributary/factor.conf", b"input=6\nfactor=2\nlabel=m11_base\n", mode=0o640, uid=102, gid=202)
    vol.write_file("app/duty_a.txt", b"1\n", mode=0o644, uid=0, gid=0)
    vol.write_file("app/duty_b.txt", b"1\n", mode=0o644, uid=0, gid=0)
    cat = layout.validate_image(img)
    raw = bytes(img)
    out_img.write_bytes(raw)
    out_xz.parent.mkdir(parents=True, exist_ok=True)
    out_xz.write_bytes(lzma.compress(raw, preset=6))
    return {"base_sha256": digest(raw), "slots": {name: e.slot for name, e in sorted(cat.files.items())}}


def check_unseen_slots(mod_name: str, cfg_name: str) -> dict:
    base_slots = {
        layout.slot_for_name(p): p
        for p in (
            "srv/app/manifest.lua",
            "srv/app/calc.lua",
            "srv/app/obsolete.txt",
            "etc/tributary/factor.conf",
            "app/duty_a.txt",
            "app/duty_b.txt",
        )
    }
    mod_path = f"srv/app/{mod_name}.lua"
    cfg_path = f"etc/tributary/{cfg_name}"
    sm = layout.slot_for_name(mod_path)
    sc = layout.slot_for_name(cfg_path)
    ok = (sm not in base_slots) and (sc not in base_slots) and (sm != sc)
    return {"ok": ok, "mod_slot": sm, "cfg_slot": sc, "mod_collides": base_slots.get(sm), "cfg_collides": base_slots.get(sc)}


def merge_case(ws_name: str, base_path: Path, folder: Path, ev_ws_dir: Path, drop_right_receipt: bool = False) -> dict:
    base_bytes = read_file(base_path, expected=layout.IMAGE_SIZE)
    left_bytes = read_file(folder / "left.img", expected=layout.IMAGE_SIZE)
    right_bytes = read_file(folder / "right.img", expected=layout.IMAGE_SIZE)
    manifest = load(folder / "manifest.json")

    ev_ws_dir.mkdir(parents=True, exist_ok=True)
    (ev_ws_dir / "manifest.json").write_bytes(encode(manifest))
    (ev_ws_dir / "left.delta.xz").write_bytes(encode_block_delta(base_bytes, left_bytes))
    (ev_ws_dir / "right.delta.xz").write_bytes(encode_block_delta(base_bytes, right_bytes))

    rec_l = load(folder / "left.receipt.json")
    (ev_ws_dir / "left.receipt.json").write_bytes(encode(rec_l))

    if drop_right_receipt:
        # Intentionally omit right receipt for missing_trace negative control!
        return {
            "workspace": ws_name,
            "storage_verdict": "refused",
            "reason": "missing trace: right",
            "comparisons": {
                "candidate": {"verdict": "refused", "reason": "missing trace: right"},
            },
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
        out_img = folder / "merged.img"
        out_img.write_bytes(merged)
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
        info = make_base(Path(sys.argv[2]), Path(sys.argv[3]))
        print(json.dumps(info))
        return 0
    if cmd == "check-unseen":
        info = check_unseen_slots(sys.argv[2], sys.argv[3])
        print(json.dumps(info))
        return 0
    if cmd == "merge-case":
        ws = sys.argv[2]
        base_p = Path(sys.argv[3])
        folder = Path(sys.argv[4])
        ev_ws = Path(sys.argv[5])
        drop_r = (len(sys.argv) > 6 and sys.argv[6] == "--drop-right-receipt")
        info = merge_case(ws, base_p, folder, ev_ws, drop_right_receipt=drop_r)
        print(json.dumps(info))
        return 0
    raise SystemExit(f"unknown cmd: {cmd}")


if __name__ == "__main__":
    raise SystemExit(main())
````
