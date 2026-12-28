#!/usr/bin/env python3
"""Optional reproducible Linux e2fsprogs (`e2fsck -fn` + `debugfs`) inspection helper for M10 ext4 images.

Run from disk/ on Linux to cross-check the same images parsed by replay.py.
"""
import argparse
import hashlib
import json
import lzma
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve()
for cand in (HERE.parent, HERE.parents[2] if len(HERE.parents) > 2 else HERE.parent):
    if (cand / "machine" / "m10" / "verify.py").is_file():
        if str(cand) not in sys.path:
            sys.path.insert(0, str(cand))
        break

from machine.m10.verify import BOOTED_CASES, reconstruct_image


def inspect_evidence_dir(ev_dir: Path) -> dict:
    base_bytes = lzma.decompress((ev_dir / "base_img.xz").read_bytes())
    report = {}
    with tempfile.TemporaryDirectory(prefix="m10-linux-inspect-") as td:
        td_p = Path(td)
        for cid in BOOTED_CASES:
            delta = None if cid == "arithmetic_base" else (ev_dir / f"{cid}.delta.xz")
            raw = reconstruct_image(base_bytes, delta)
            img = td_p / f"{cid}.img"
            img.write_bytes(raw)
            fsck = subprocess.run(["e2fsck", "-fn", str(img)], capture_output=True, text=True)
            if fsck.returncode != 0:
                raise RuntimeError(f"e2fsck failed on {cid}: {fsck.stdout}\n{fsck.stderr}")
            ls_srv = subprocess.run(["debugfs", "-R", "ls -l /srv/app", str(img)], capture_output=True, text=True, check=True).stdout
            ls_etc = subprocess.run(["debugfs", "-R", "ls -l /etc/tributary", str(img)], capture_output=True, text=True, check=True).stdout
            prov = subprocess.run(["debugfs", "-R", "cat /etc/m10-provenance.json", str(img)], capture_output=True, text=True, check=True).stdout
            report[cid] = {
                "image_sha256": hashlib.sha256(raw).hexdigest(),
                "e2fsck_rc": fsck.returncode,
                "srv_app_listing": [l.strip() for l in ls_srv.splitlines() if l.strip()],
                "etc_tributary_listing": [l.strip() for l in ls_etc.splitlines() if l.strip()],
                "provenance": json.loads(prov),
            }
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("target", nargs="?", default=str(HERE.parents[2] / "evidence/live.tar.xz"), help="evidence.tar.xz or run dir containing evidence/")
    args = ap.parse_args(argv)
    p = Path(args.target).resolve()
    if p.is_file() and p.name.endswith(".tar.xz"):
        with tempfile.TemporaryDirectory(prefix="m10-linux-extract-") as td:
            td_p = Path(td)
            # Only the base image and five deltas are needed by e2fsprogs.
            names = ["base_img.xz"] + [f"{case}.delta.xz" for case in BOOTED_CASES
                                      if case != "arithmetic_base"]
            with tarfile.open(p, "r:xz") as tf:
                for name in names:
                    member = tf.getmember("evidence/" + name)
                    if not member.isfile():
                        raise ValueError(f"Expected a regular file for {name}")
                    with tf.extractfile(member) as stream:
                        (td_p / name).write_bytes(stream.read())
            rep = inspect_evidence_dir(td_p)
    else:
        ev = p / "evidence" if (p / "evidence").is_dir() else p
        rep = inspect_evidence_dir(ev)
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
