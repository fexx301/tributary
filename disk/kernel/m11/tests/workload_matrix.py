"""Pre-registered M11.3 seeded 1,000-pair workload generator & ordinary-directory serial oracle.

Deterministic given `--seed` (default 20261228). Used identically:
  1. Inside the Linux 6.18.66 KVM guest to drive ALL 1,000 pairs through real `tributary_stable.ko` mounts.
  2. Offline on macOS/Linux by `kernel/m11/verify.py` to independently recompute expected categories
     and cross-check dual LR/RL serial ordinary-directory outcomes.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import random
import shutil
import stat
import sys
import tempfile

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from stable import layout
from stable.recorder import StableVolume

DEFAULT_SEED = 20261228
DEFAULT_PAIRS = 1000

MATRIX_DIRS = ["", "app", "etc", "etc/tributary", "srv", "srv/app"]

# Pre-registered category counts summing to 1,000 (500 independent accept, 500 conflict refuse)
CATEGORY_COUNTS: tuple[tuple[str, int, str], ...] = (
    ("independent_distinct_edits", 200, "accept"),
    ("independent_new_creates", 150, "accept"),
    ("independent_shared_reads_and_writes", 100, "accept"),
    ("independent_meta_and_truncate", 50, "accept"),
    ("conflict_same_file_write_write", 120, "refuse"),
    ("conflict_read_write_dependency", 100, "refuse"),
    ("conflict_write_skew_swap", 60, "refuse"),
    ("conflict_absent_lookup_vs_create", 60, "refuse"),
    ("conflict_dir_list_vs_create", 50, "refuse"),
    ("conflict_delete_vs_edit_or_read", 50, "refuse"),
    ("conflict_slot_collision_or_reuse", 30, "refuse"),
    ("conflict_reverted_write_vs_read", 30, "refuse"),
)
assert sum(c for _, c, _ in CATEGORY_COUNTS) == 1000


def _build_disjoint_pool() -> dict:
    """Deterministically pick collision-free canonical paths in our predeclared directories."""
    used_slots: set[int] = set()
    base_files: list[str] = []
    # Reserve known vectors + base files
    for p in (
        "srv/app/calc.lua",
        "etc/tributary/factor.conf",
        "srv/app/shared_0.txt",
        "srv/app/shared_1.txt",
        "app/duty_a.txt",
        "app/duty_b.txt",
    ):
        s = layout.slot_for_name(p)
        assert s not in used_slots
        used_slots.add(s)
        base_files.append(p)

    # Add 24 base files across srv/app, etc/tributary, app with strictly disjoint slots
    prefixes = ("srv/app", "etc/tributary", "app")
    idx = 0
    while len(base_files) < 30:
        cand = f"{prefixes[idx % 3]}/base_{idx:02d}.dat"
        idx += 1
        s = layout.slot_for_name(cand)
        if s in used_slots or s == 943:
            continue
        used_slots.add(s)
        base_files.append(cand)

    # Add 40 fresh-create candidate paths with strictly disjoint slots (also disjoint from base_files & 943)
    fresh_files: list[str] = []
    idx = 0
    while len(fresh_files) < 40:
        cand = f"{prefixes[idx % 3]}/new_{idx:03d}.dat"
        idx += 1
        s = layout.slot_for_name(cand)
        if s in used_slots or s == 943:
            continue
        used_slots.add(s)
        fresh_files.append(cand)

    return {
        "base_files": base_files,
        "fresh_files": fresh_files,
        "collision_pair": ("app/col_16.dat", "app/col_18.dat"),  # both map to slot 943, block 15104
    }


PATH_POOL = _build_disjoint_pool()


def build_matrix_base_image() -> tuple[bytearray, dict]:
    """Build the common base 64 MiB v1 image shared by all 1,000 seeded pairs."""
    img = layout.init_image()
    vol = StableVolume(img, tracked=False)
    initial_files: dict[str, dict] = {}
    for i, path in enumerate(PATH_POOL["base_files"]):
        if path in ("app/duty_a.txt", "app/duty_b.txt"):
            data = b"1\n"
            mode, uid, gid = 0o644, 0, 0
        elif path == "srv/app/calc.lua":
            data = b"return function(x, f)\n  return x * f\nend\n"
            mode, uid, gid = 0o644, 101, 201
        elif path == "etc/tributary/factor.conf":
            data = b"input=6\nfactor=2\nlabel=matrix_base\n"
            mode, uid, gid = 0o640, 102, 202
        else:
            # Mix of small and multi-block (5-12 KiB) files so truncates & offset writes exercise real multi-block slots
            if i % 4 == 0:
                data = (f"base-{i:02d}-" * 600).encode("utf-8")[:5000]
            else:
                data = f"base-content-{i:02d}\n".encode("utf-8")
            mode, uid, gid = 0o644, 0, 0
        vol.write_file(path, data, mode=mode, uid=uid, gid=gid)
        initial_files[path] = {
            "mode": mode,
            "uid": uid,
            "gid": gid,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    layout.validate_image(img)
    return img, {
        "declared_dirs": list(MATRIX_DIRS),
        "file_count": len(initial_files),
        "files": initial_files,
    }


def generate_seeded_pairs(seed: int = DEFAULT_SEED, total_pairs: int = DEFAULT_PAIRS) -> list[dict]:
    """Generate deterministic seeded pairs matching CATEGORY_COUNTS (scaled proportionally if total_pairs != 1000)."""
    rng = random.Random(seed)
    base_files = PATH_POOL["base_files"]
    editable_base = [p for p in base_files if p not in ("app/duty_a.txt", "app/duty_b.txt")]
    fresh_files = PATH_POOL["fresh_files"]
    col_a, col_b = PATH_POOL["collision_pair"]

    if total_pairs == 1000:
        plan = list(CATEGORY_COUNTS)
    else:
        # Proportional scaling preserving all 12 categories
        plan = []
        rem = total_pairs
        for idx, (cat, cnt, exp) in enumerate(CATEGORY_COUNTS):
            if idx == len(CATEGORY_COUNTS) - 1:
                c = max(1, rem)
            else:
                c = max(1, round(cnt * total_pairs / 1000))
                rem -= c
            plan.append((cat, c, exp))

    pairs: list[dict] = []
    pair_id = 0
    for category, count, expected in plan:
        for k in range(count):
            # 20% uncached, 80% cached across EVERY category
            mode = "uncached" if (pair_id % 5 == 0) else "cached"
            tag = f"p{pair_id:04d}_{rng.randint(1000, 9999)}"
            left_ops: list[dict] = []
            right_ops: list[dict] = []

            if category == "independent_distinct_edits":
                f1, f2 = rng.sample(editable_base, 2)
                left_ops = [{"op": "write", "path": f1, "text": f"L-{tag}-edit\n"}]
                right_ops = [{"op": "write", "path": f2, "text": f"R-{tag}-edit\n"}]

            elif category == "independent_new_creates":
                n1, n2 = rng.sample(fresh_files, 2)
                left_ops = [{"op": "create", "path": n1, "text": f"L-new-{tag}\n", "mode": 0o640}]
                right_ops = [{"op": "create", "path": n2, "text": f"R-new-{tag}\n", "mode": 0o600}]

            elif category == "independent_shared_reads_and_writes":
                shared = rng.choice(editable_base[:4])
                others = [p for p in editable_base if p != shared]
                w1, w2 = rng.sample(others, 2)
                left_ops = [
                    {"op": "read", "path": shared},
                    {"op": "write", "path": w1, "text": f"L-from-{shared}-{tag}\n"},
                ]
                right_ops = [
                    {"op": "read", "path": shared},
                    {"op": "write", "path": w2, "text": f"R-from-{shared}-{tag}\n"},
                ]

            elif category == "independent_meta_and_truncate":
                f1, f2 = rng.sample(editable_base, 2)
                if k % 2 == 0:
                    left_ops = [{"op": "chmod", "path": f1, "mode": 0o600}, {"op": "truncate", "path": f1, "size": 12}]
                    right_ops = [{"op": "append", "path": f2, "text": f"+{tag}\n"}]
                else:
                    left_ops = [{"op": "pwrite", "path": f1, "offset": 4, "text": f"MID-{tag}"}]
                    right_ops = [{"op": "chmod", "path": f2, "mode": 0o644}, {"op": "chown", "path": f2, "uid": 111, "gid": 222}]

            elif category == "conflict_same_file_write_write":
                f = rng.choice(editable_base)
                if k % 3 == 0:
                    # Identical edits on same file -> still MUST refuse!
                    same_txt = f"SAME-{tag}\n"
                    left_ops = [{"op": "write", "path": f, "text": same_txt}]
                    right_ops = [{"op": "write", "path": f, "text": same_txt}]
                else:
                    left_ops = [{"op": "write", "path": f, "text": f"L-div-{tag}\n"}]
                    right_ops = [{"op": "write", "path": f, "text": f"R-div-{tag}\n"}]

            elif category == "conflict_read_write_dependency":
                f_shared, f_other = rng.sample(editable_base, 2)
                if k % 2 == 0:
                    left_ops = [{"op": "read", "path": f_shared}, {"op": "write", "path": f_other, "text": f"L-dep-{tag}\n"}]
                    right_ops = [{"op": "write", "path": f_shared, "text": f"R-mut-{tag}\n"}]
                else:
                    left_ops = [{"op": "stat", "path": f_shared}, {"op": "write", "path": f_other, "text": f"L-stat-{tag}\n"}]
                    right_ops = [{"op": "chmod", "path": f_shared, "mode": 0o600}]

            elif category == "conflict_write_skew_swap":
                # Classic off-duty write skew on app/duty_a.txt & app/duty_b.txt
                left_ops = [{"op": "off_duty", "peer": "app/duty_b.txt", "target": "app/duty_a.txt"}]
                right_ops = [{"op": "off_duty", "peer": "app/duty_a.txt", "target": "app/duty_b.txt"}]

            elif category == "conflict_absent_lookup_vs_create":
                absent = rng.choice(fresh_files)
                other = rng.choice(editable_base)
                left_ops = [
                    {"op": "stat_absent", "path": absent},
                    {"op": "write", "path": other, "text": f"L-saw-absent-{tag}\n"},
                ]
                right_ops = [{"op": "create", "path": absent, "text": f"R-created-{tag}\n", "mode": 0o644}]

            elif category == "conflict_dir_list_vs_create":
                new_f = rng.choice(fresh_files)
                other = rng.choice(editable_base)
                list_dir = rng.choice(["", "srv/app", "etc/tributary", "app"])
                left_ops = [
                    {"op": "listdir", "path": list_dir},
                    {"op": "write", "path": other, "text": f"L-listed-{tag}\n"},
                ]
                right_ops = [{"op": "create", "path": new_f, "text": f"R-after-list-{tag}\n", "mode": 0o644}]

            elif category == "conflict_delete_vs_edit_or_read":
                f = rng.choice(editable_base)
                other = rng.choice([p for p in editable_base if p != f])
                if k % 2 == 0:
                    left_ops = [{"op": "unlink", "path": f}]
                    right_ops = [{"op": "write", "path": f, "text": f"R-edit-del-{tag}\n"}]
                else:
                    left_ops = [{"op": "unlink", "path": f}]
                    right_ops = [{"op": "read", "path": f}, {"op": "write", "path": other, "text": f"R-read-del-{tag}\n"}]

            elif category == "conflict_slot_collision_or_reuse":
                # Both branches create distinct names that hash to slot 943 (block 15104)!
                left_ops = [{"op": "create", "path": col_a, "text": f"L-col16-{tag}\n", "mode": 0o644}]
                right_ops = [{"op": "create", "path": col_b, "text": f"R-col18-{tag}\n", "mode": 0o644}]

            elif category == "conflict_reverted_write_vs_read":
                f = rng.choice(editable_base)
                other = rng.choice([p for p in editable_base if p != f])
                left_ops = [{"op": "revert_write", "path": f, "temp_text": f"TEMP-{tag}\n"}]
                right_ops = [{"op": "read", "path": f}, {"op": "write", "path": other, "text": f"R-read-rev-{tag}\n"}]

            pairs.append(
                {
                    "pair_id": pair_id,
                    "category": category,
                    "expected": expected,
                    "mode": mode,
                    "left_ops": left_ops,
                    "right_ops": right_ops,
                }
            )
            pair_id += 1

    # Deterministic shuffle so categories and modes interleave cleanly
    rng.shuffle(pairs)
    for idx, p in enumerate(pairs):
        p["run_order"] = idx
    return pairs


def run_ops_on_dir(root: Path, ops: list[dict], *, apply_chown: bool = True) -> list[dict]:
    """Execute one branch's ops using ordinary POSIX syscalls against a mounted directory (native FS or ordinary dir!)."""
    outcomes = []
    for op in ops:
        kind = op["op"]
        if kind == "write":
            p = root / op["path"]
            data = op["text"].encode("utf-8")
            with open(p, "wb") as f:
                f.write(data)
                f.flush()
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "len": len(data)})

        elif kind == "create":
            p = root / op["path"]
            data = op["text"].encode("utf-8")
            mode = op.get("mode", 0o644)
            fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            os.chmod(p, mode)
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "len": len(data), "mode": mode})

        elif kind == "read":
            p = root / op["path"]
            data = p.read_bytes()
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "sha256": hashlib.sha256(data).hexdigest(), "len": len(data)})

        elif kind == "stat":
            st = (root / op["path"]).stat()
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "size": st.st_size, "mode": stat.S_IMODE(st.st_mode)})

        elif kind == "stat_absent":
            p = root / op["path"]
            try:
                p.stat()
                outcomes.append({"op": kind, "path": op["path"], "rc": 0, "exists": True})
            except FileNotFoundError:
                outcomes.append({"op": kind, "path": op["path"], "rc": 2, "exists": False})

        elif kind == "chmod":
            p = root / op["path"]
            os.chmod(p, op["mode"])
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "mode": op["mode"]})

        elif kind == "chown":
            p = root / op["path"]
            if apply_chown and os.geteuid() == 0:
                os.chown(p, op["uid"], op["gid"])
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "uid": op["uid"], "gid": op["gid"]})

        elif kind == "truncate":
            p = root / op["path"]
            os.truncate(p, op["size"])
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "size": op["size"]})

        elif kind == "append":
            p = root / op["path"]
            data = op["text"].encode("utf-8")
            with open(p, "ab") as f:
                f.write(data)
                f.flush()
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "appended": len(data)})

        elif kind == "pwrite":
            p = root / op["path"]
            data = op["text"].encode("utf-8")
            fd = os.open(str(p), os.O_RDWR)
            try:
                os.pwrite(fd, data, op["offset"])
            finally:
                os.close(fd)
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "offset": op["offset"], "len": len(data)})

        elif kind == "unlink":
            os.unlink(root / op["path"])
            outcomes.append({"op": kind, "path": op["path"], "rc": 0})

        elif kind == "listdir":
            target = root / op["path"] if op["path"] else root
            names = sorted(os.listdir(target))
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "count": len(names)})

        elif kind == "off_duty":
            peer_val = int((root / op["peer"]).read_text().strip())
            wrote = False
            if peer_val == 1:
                with open(root / op["target"], "wb") as f:
                    f.write(b"0\n")
                    f.flush()
                wrote = True
            outcomes.append({"op": kind, "peer": op["peer"], "target": op["target"], "peer_val": peer_val, "wrote": wrote})

        elif kind == "revert_write":
            p = root / op["path"]
            orig = p.read_bytes()
            with open(p, "wb") as f:
                f.write(op["temp_text"].encode("utf-8"))
                f.flush()
            with open(p, "wb") as f:
                f.write(orig)
                f.flush()
            outcomes.append({"op": kind, "path": op["path"], "rc": 0, "reverted_len": len(orig)})

        else:
            raise ValueError(f"unknown op kind: {kind!r}")
    return outcomes


def snapshot_ordinary_dir(root: Path, *, check_owner: bool = True) -> dict:
    """Canonical comparable snapshot of all regular files in an ordinary directory."""
    out = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        st = p.stat()
        rel = p.relative_to(root).as_posix()
        data = p.read_bytes()
        entry = {
            "mode": stat.S_IMODE(st.st_mode),
            "size": len(data),
            "payload_sha256": hashlib.sha256(data).hexdigest(),
        }
        if check_owner:
            entry["uid"] = st.st_uid
            entry["gid"] = st.st_gid
        out[rel] = entry
    return out


def run_ordinary_dir_serial_oracle(
    base_bytes: bytes | bytearray,
    declared_dirs: list[str],
    left_ops: list[dict],
    right_ops: list[dict],
    *,
    apply_chown: bool = True,
) -> dict:
    """Independent ordinary-directory harness running BOTH serial orders (LR and RL)."""
    cat = layout.validate_image(base_bytes, include_data=True)
    results = {}
    for order_name, first_ops, second_ops in (("LR", left_ops, right_ops), ("RL", right_ops, left_ops)):
        with tempfile.TemporaryDirectory(prefix=f"m11-oracle-{order_name}-") as td:
            root = Path(td)
            for d in declared_dirs:
                if d:
                    (root / d).mkdir(parents=True, exist_ok=True)
            for fname, entry in cat.files.items():
                fp = root / fname
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(entry.data or b"")
                os.chmod(fp, entry.mode)
                if apply_chown and os.geteuid() == 0:
                    os.chown(fp, entry.uid, entry.gid)
            o1 = run_ops_on_dir(root, first_ops, apply_chown=apply_chown)
            o2 = run_ops_on_dir(root, second_ops, apply_chown=apply_chown)
            results[order_name] = {
                "first_outcomes": o1,
                "second_outcomes": o2,
                "tree": snapshot_ordinary_dir(root, check_owner=(apply_chown and os.geteuid() == 0)),
            }
    return results


def catalog_to_comparable_tree(img_bytes: bytes | bytearray, *, check_owner: bool = True) -> dict:
    cat = layout.validate_image(img_bytes)
    out = {}
    for fname, e in sorted(cat.files.items()):
        entry = {
            "mode": e.mode,
            "size": e.size,
            "payload_sha256": e.payload_sha256,
        }
        if check_owner:
            entry["uid"] = e.uid
            entry["gid"] = e.gid
        out[fname] = entry
    return out
