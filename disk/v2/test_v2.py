"""Comprehensive unit and adversarial tests for Tributary Disk v2 (tributary-ns-v2)."""
import copy
import errno
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal
from merge import digest, encode
from v2 import alloc_collision_demo
from v2.checker import verify_root
from v2.merger import build_v2_manifest, merge_roots
from v2.store import ChunkStore, EMPTY_SHA256, PROFILE_V2, ROOT_DIR_ID, make_empty_root
from v2.volume import V2Volume


def _snapshot_tree(store: ChunkStore, root_sha: str) -> dict:
    """Materialize path -> {kind, mode, uid, gid, bytes} for exact serial-order comparison."""
    rep = verify_root(store, root_sha, verify_chunk_bytes=True)
    root = store.get_root(root_sha)
    out = {}
    for p, meta in rep.paths.items():
        if meta["kind"] == "dir":
            out[p] = {"kind": "dir", "mode": meta["mode"], "uid": meta["uid"], "gid": meta["gid"]}
        else:
            node = root["nodes"][meta["id"]]
            raw = store.read_file_bytes(node["chunks"], node["size"], node["content_sha256"])
            out[p] = {
                "kind": "file",
                "mode": meta["mode"],
                "uid": meta["uid"],
                "gid": meta["gid"],
                "size": meta["size"],
                "sha256": meta["content_sha256"],
                "bytes": raw,
            }
    return out


class V2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root_dir = Path(self.tmp.name)
        # Use 4 KiB chunk size in unit tests for fast boundary tests; 256 KiB also tested explicitly.
        self.store = ChunkStore(self.root_dir / "store", chunk_size=4096, sync_chunks=False)
        self.empty_sha = self.store.put_root(make_empty_root(chunk_size=4096))

    def tearDown(self):
        self.tmp.cleanup()

    def _make_base(self, setup_fn):
        vol = V2Volume(self.store, self.empty_sha, side="base", nonce="base000001")
        setup_fn(vol)
        base_sha, _ = vol.seal()
        # Reset base parent to None? Keep lineage valid (empty_sha exists in store!)
        manifest = build_v2_manifest(base_sha, self.store.chunk_size)
        return base_sha, manifest

    def _run_pair(self, base_sha: str, manifest: dict, left_fn, right_fn):
        lv = V2Volume(self.store, base_sha, side="left")
        rv = V2Volume(self.store, base_sha, side="right")
        left_fn(lv)
        right_fn(rv)
        l_sha, l_tr = lv.seal(manifest)
        r_sha, r_tr = rv.seal(manifest)
        rep = {}
        m_sha = merge_roots(self.store, manifest, l_sha, r_sha, l_tr, r_tr, rep)
        return m_sha, rep, l_sha, r_sha, l_tr, r_tr

    def _serial_ref(self, base_sha: str, first_fn, second_fn):
        v = V2Volume(self.store, base_sha, side="ref")
        first_fn(v)
        second_fn(v)
        sha, _ = v.seal()
        return _snapshot_tree(self.store, sha)

    # ---- 1. Allocator collision prototype ----

    def test_01_allocator_collision_prototype(self):
        res = alloc_collision_demo.run_demo()
        self.assertEqual(res["left_allocated_block"], 16)
        self.assertEqual(res["right_allocated_block"], 16)
        self.assertEqual(res["colliding_physical_blocks"], [16])
        self.assertTrue(res["naive_splice_corrupts_beta"])
        self.assertIn("refused", res["safe_detector_verdict"])

    # ---- 2. Independent read-only checker negative tests ----

    def test_02_checker_catches_all_corruptions(self):
        def seed(v: V2Volume):
            v.mkdir("a/b", parents=True)
            v.write_file("a/b/data.bin", b"A" * 5000)
            v.write_file("a/del.txt", b"bye")
            v.unlink("a/del.txt")

        base_sha, _ = self._make_base(seed)
        rep = verify_root(self.store, base_sha)
        self.assertEqual(rep.file_count, 1)
        self.assertEqual(rep.dir_count, 3)  # root, a, a/b
        self.assertEqual(rep.tombstone_count, 1)

        base = self.store.get_root(base_sha)
        file_id = rep.paths["a/b/data.bin"]["id"]
        dir_a_id = rep.paths["a"]["id"]
        dir_b_id = rep.paths["a/b"]["id"]
        tomb_id = next(iter(base["tombstones"]))

        # 2a. Wrong expected_parent
        with self.assertRaises(Refusal):
            verify_root(self.store, base_sha, expected_parent="0" * 64, check_parent=True)

        # 2b. Missing parent root object
        bad = copy.deepcopy(base)
        bad["parent"] = "f" * 64
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "missing parent"):
            verify_root(self.store, bad_sha)

        # 2c. Ancestry cycle (a/b points back to a)
        bad = copy.deepcopy(base)
        bad["nodes"][dir_b_id]["entries"]["loop"] = dir_a_id
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "cycle"):
            verify_root(self.store, bad_sha)

        # 2d. Duplicate parent link (hidden hard link)
        bad = copy.deepcopy(base)
        bad["nodes"][ROOT_DIR_ID]["entries"]["dup.bin"] = file_id
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "duplicate parent"):
            verify_root(self.store, bad_sha)

        # 2e. Stale reference to tombstoned node
        bad = copy.deepcopy(base)
        bad["nodes"][dir_a_id]["entries"]["ghost"] = tomb_id
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "tombstoned"):
            verify_root(self.store, bad_sha)

        # 2f. Active/tombstone overlap
        bad = copy.deepcopy(base)
        bad["tombstones"][file_id] = {"id": file_id, "kind": "file"}
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "overlap"):
            verify_root(self.store, bad_sha)

        # 2g. Unreachable orphan node
        bad = copy.deepcopy(base)
        bad["nodes"]["orphan_1"] = {
            "id": "orphan_1",
            "kind": "file",
            "mode": 0o644,
            "uid": 0,
            "gid": 0,
            "size": 0,
            "content_sha256": EMPTY_SHA256,
            "chunks": [],
        }
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "orphan"):
            verify_root(self.store, bad_sha)

        # 2h. Special mode bits rejected
        bad = copy.deepcopy(base)
        bad["nodes"][file_id]["mode"] = 0o4755
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "unsupported mode"):
            verify_root(self.store, bad_sha)

        # 2i. Wrong declared file length
        bad = copy.deepcopy(base)
        bad["nodes"][file_id]["size"] = 4999
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "length mismatch"):
            verify_root(self.store, bad_sha)

        # 2j. Non-canonical short interior chunk
        s1, l1 = self.store.put_chunk(b"hello")
        s2, l2 = self.store.put_chunk(b"world")
        bad = copy.deepcopy(base)
        bad["nodes"][file_id]["chunks"] = [[s1, l1], [s2, l2]]
        bad["nodes"][file_id]["size"] = 10
        bad["nodes"][file_id]["content_sha256"] = hashlib.sha256(b"helloworld").hexdigest()
        bad_sha = self.store.put_root(bad)
        with self.assertRaisesRegex(Refusal, "short interior chunk"):
            verify_root(self.store, bad_sha)

        # 2k. Corrupt chunk bytes on disk & missing chunk on disk (isolated store copy)
        iso_store = ChunkStore(self.root_dir / "iso_store", chunk_size=4096, sync_chunks=True)
        e_sha = iso_store.put_root(make_empty_root(chunk_size=4096))
        v = V2Volume(iso_store, e_sha, side="base")
        v.write_file("x.bin", b"Z" * 100)
        x_sha, _ = v.seal()
        c_hex = iso_store.get_root(x_sha)["nodes"][verify_root(iso_store, x_sha).paths["x.bin"]["id"]]["chunks"][0][0]
        cp = iso_store.chunk_path(c_hex)
        orig = cp.read_bytes()
        cp.write_bytes(b"Q" * 100)
        with self.assertRaisesRegex(Refusal, "corrupt chunk digest"):
            verify_root(iso_store, x_sha)
        cp.unlink()
        with self.assertRaisesRegex(Refusal, "missing chunk"):
            verify_root(iso_store, x_sha)
        # Restore chunk and confirm clean again
        cp.write_bytes(orig)
        verify_root(iso_store, x_sha)

    # ---- 3. Out-of-space (ENOSPC) and interrupted publication keep ancestors intact ----

    def test_03_enospc_and_interrupted_publication_preserve_ancestors(self):
        dur_store = ChunkStore(self.root_dir / "dur_store", chunk_size=4096, sync_chunks=True)
        e_sha = dur_store.put_root(make_empty_root(chunk_size=4096))
        v0 = V2Volume(dur_store, e_sha, side="base")
        v0.write_file("keep.txt", b"immutable ancestor data")
        base_sha, _ = v0.seal()
        m = build_v2_manifest(base_sha, 4096)

        lv = V2Volume(dur_store, base_sha, side="left")
        lv.write_file("left.txt", b"L")
        l_sha, l_tr = lv.seal(m)

        rv = V2Volume(dur_store, base_sha, side="right")
        rv.write_file("right.txt", b"R")
        r_sha, r_tr = rv.seal(m)

        for fail_stage in ("before_write", "before_fsync", "before_publish"):
            def crash(stage, target=fail_stage):
                if stage == target:
                    raise OSError(errno.ENOSPC, "No space left on device")

            rep = {}
            with self.assertRaises(OSError) as ctx:
                merge_roots(dur_store, m, l_sha, r_sha, l_tr, r_tr, rep, checkpoint=crash)
            self.assertEqual(ctx.exception.errno, errno.ENOSPC)
            # Ancestors remain 100% intact & verifiable, and no stale temp files remain
            verify_root(dur_store, base_sha)
            verify_root(dur_store, l_sha, expected_parent=base_sha, check_parent=True)
            verify_root(dur_store, r_sha, expected_parent=base_sha, check_parent=True)
            leftovers = list(dur_store.roots_dir.glob(".root-*"))
            self.assertEqual(leftovers, [])

        # Retry cleanly after space restored
        rep = {}
        m_sha = merge_roots(dur_store, m, l_sha, r_sha, l_tr, r_tr, rep)
        self.assertEqual(rep["storage_verdict"], "accepted")
        verify_root(dur_store, m_sha, expected_parent=base_sha, check_parent=True)

    # ---- 4. Chunk-boundary edits, holes, truncate, incremental bytes ----

    def test_04_chunk_boundary_edits_and_truncate(self):
        # 256 KiB chunk store to match production chunk size
        big_store = ChunkStore(self.root_dir / "big_store", chunk_size=256 << 10, sync_chunks=False)
        e_sha = big_store.put_root(make_empty_root(chunk_size=256 << 10))
        cs = 256 << 10
        initial = bytes((i * 31) % 251 for i in range(cs * 3 + 123))  # 768 KiB + 123 B

        v0 = V2Volume(big_store, e_sha, side="base")
        v0.write_file("big.bin", initial)
        v0.write_file("peer.txt", b"base")
        base_sha, _ = v0.seal()
        m = build_v2_manifest(base_sha, cs)

        written_before = big_store.physical_bytes_written
        lv = V2Volume(big_store, base_sha, side="left")
        # Edit strictly across boundary between chunk 0 and chunk 1!
        patch = b"BOUNDARY_PATCH_123456"
        lv.write_at("big.bin", cs - 10, patch)
        l_sha, l_tr = lv.seal(m)
        written_delta = big_store.physical_bytes_written - written_before
        # Only 2 chunks (512 KiB) + small root json written, NOT all 4 chunks (~768 KiB)!
        self.assertLess(written_delta, cs * 2 + 16384)
        self.assertEqual(lv.read_at("big.bin", cs - 14, len(patch) + 8), initial[cs - 14 : cs - 10] + patch + initial[cs - 10 + len(patch) : cs - 10 + len(patch) + 4])

        rv = V2Volume(big_store, base_sha, side="right")
        rv.write_file("peer.txt", b"right-updated")
        r_sha, r_tr = rv.seal(m)

        rep = {}
        m_sha = merge_roots(big_store, m, l_sha, r_sha, l_tr, r_tr, rep)
        self.assertEqual(rep["storage_verdict"], "accepted")
        expected_big = bytearray(initial)
        expected_big[cs - 10 : cs - 10 + len(patch)] = patch
        vm = V2Volume(big_store, m_sha, side="check")
        self.assertEqual(vm.read_file("big.bin"), bytes(expected_big))
        self.assertEqual(vm.read_file("peer.txt"), b"right-updated")

        # Truncate shrink across chunks, grow with zero-fill, write past EOF, truncate to 0
        vm.truncate("big.bin", cs + 5)
        self.assertEqual(vm.read_file("big.bin"), bytes(expected_big[: cs + 5]))
        vm.truncate("big.bin", cs * 2 + 10)
        self.assertEqual(vm.read_file("big.bin"), bytes(expected_big[: cs + 5]) + bytes(cs + 5))
        vm.write_at("big.bin", cs * 3 + 2, b"END")
        got = vm.read_file("big.bin")
        self.assertEqual(len(got), cs * 3 + 5)
        self.assertEqual(got[-5:], b"\x00\x00END")
        vm.truncate("big.bin", 0)
        self.assertEqual(vm.read_file("big.bin"), b"")
        s_sha, _ = vm.seal()
        verify_root(big_store, s_sha)

    # ---- 5. Nested/empty dirs, atomic replace, cross-dir rename, open handles ----

    def test_05_namespace_ops_and_serial_equivalence(self):
        def seed(v: V2Volume):
            v.mkdir("src/a", parents=True)
            v.mkdir("src/b", parents=True)
            v.mkdir("empty_dir")
            v.write_file("src/a/app.py", b"v1")
            v.write_file("src/b/cfg.ini", b"k=1")
            v.write_file("src/b/old.txt", b"remove_me")

        base_sha, m = self._make_base(seed)

        def left_ops(v: V2Volume):
            # Atomic replace via temp file + rename
            v.write_file("src/a/.app.py.tmp", b"v2-atomic", mode=0o750)
            v.rename("src/a/.app.py.tmp", "src/a/app.py")
            v.mkdir("new_empty/deep", parents=True)

        def right_ops(v: V2Volume):
            # Cross-directory rename + delete + rmdir empty_dir
            v.mkdir("archive")
            v.rename("src/b/cfg.ini", "archive/cfg.ini")
            v.unlink("src/b/old.txt")
            v.rmdir("empty_dir")

        m_sha, rep, *_ = self._run_pair(base_sha, m, left_ops, right_ops)
        self.assertEqual(rep["storage_verdict"], "accepted")
        got = _snapshot_tree(self.store, m_sha)
        ref_lr = self._serial_ref(base_sha, left_ops, right_ops)
        ref_rl = self._serial_ref(base_sha, right_ops, left_ops)
        self.assertEqual(got, ref_lr)
        self.assertEqual(got, ref_rl)
        self.assertIn("new_empty/deep", got)
        self.assertNotIn("empty_dir", got)
        self.assertEqual(got["src/a/app.py"]["bytes"], b"v2-atomic")
        self.assertEqual(got["src/a/app.py"]["mode"], 0o750)
        self.assertEqual(got["archive/cfg.ini"]["bytes"], b"k=1")

    def test_06_open_handle_unlink_while_open(self):
        base_sha, m = self._make_base(lambda v: v.write_file("live.txt", b"hello"))
        v = V2Volume(self.store, base_sha, side="left")
        fh = v.open_handle("live.txt", writable=True, append=True)
        v.unlink("live.txt")
        self.assertIsNone(v.lookup("live.txt"))
        # Still readable & writable via open handle!
        self.assertEqual(v.read_handle(fh, 0, 10), b"hello")
        v.write_handle(fh, 0, b" world")
        self.assertEqual(v.read_handle(fh, 0, 20), b"hello world")
        # Sealing with open handle MUST refuse!
        with self.assertRaisesRegex(Refusal, "open file handle"):
            v.seal(m)
        v.close_handle(fh)
        sha, _ = v.seal(m)
        rep = verify_root(self.store, sha)
        self.assertEqual(rep.file_count, 0)
        self.assertEqual(rep.tombstone_count, 1)

    # ---- 6. All 5-axis conflicts & fine-grained directory independence ----

    def test_07_five_axis_conflicts_and_dir_isolation(self):
        def seed(v: V2Volume):
            v.mkdir("d1")
            v.mkdir("d2")
            v.write_file("d1/a.txt", b"10")
            v.write_file("d1/b.txt", b"20")
            v.write_file("d2/c.txt", b"30")

        base_sha, m = self._make_base(seed)

        # Positive control: list_dir("d1") on left vs create "d2/new.txt" on right -> MERGES!
        m_sha, rep, *_ = self._run_pair(
            base_sha,
            m,
            lambda v: (v.list_dir("d1"), v.write_file("d1/a.txt", b"11")),
            lambda v: v.write_file("d2/new.txt", b"hi"),
        )
        self.assertEqual(rep["storage_verdict"], "accepted")

        # 7a. dir_list_right_w_left_r: list_dir("d1") on left vs create "d1/new.txt" on right -> REFUSE
        with self.assertRaisesRegex(Refusal, "dir_list"):
            self._run_pair(
                base_sha,
                m,
                lambda v: (v.list_dir("d1"), v.write_file("d2/c.txt", b"31")),
                lambda v: v.write_file("d1/new.txt", b"boom"),
            )

        # 7b. name_ww: both create d1/same.txt -> REFUSE
        with self.assertRaisesRegex(Refusal, "name_ww"):
            self._run_pair(
                base_sha,
                m,
                lambda v: v.write_file("d1/same.txt", b"L"),
                lambda v: v.write_file("d1/same.txt", b"R"),
            )

        # 7c. Negative lookup vs peer create -> REFUSE
        with self.assertRaisesRegex(Refusal, "name_right_w_left_r"):
            self._run_pair(
                base_sha,
                m,
                lambda v: (self.assertIsNone(v.lookup("d1/absent.txt")), v.write_file("d2/c.txt", b"fallback")),
                lambda v: v.write_file("d1/absent.txt", b"created"),
            )

        # 7d. Write skew (left reads b writes a; right reads a writes b) -> REFUSE
        with self.assertRaisesRegex(Refusal, "content_"):
            self._run_pair(
                base_sha,
                m,
                lambda v: (v.read_file("d1/b.txt"), v.write_file("d1/a.txt", b"off")),
                lambda v: (v.read_file("d1/a.txt"), v.write_file("d1/b.txt", b"off")),
            )

        # 7e. Reverted write (writes then restores original bytes) vs peer read -> REFUSE
        with self.assertRaisesRegex(Refusal, "content_"):
            self._run_pair(
                base_sha,
                m,
                lambda v: (v.write_file("d1/a.txt", b"temp"), v.write_file("d1/a.txt", b"10")),
                lambda v: (v.read_file("d1/a.txt"), v.write_file("d2/c.txt", b"seen")),
            )

        # 7f. Delete vs edit -> REFUSE
        with self.assertRaisesRegex(Refusal, "id_|name_|content_"):
            self._run_pair(
                base_sha,
                m,
                lambda v: v.unlink("d1/a.txt"),
                lambda v: v.write_file("d1/a.txt", b"edited"),
            )

        # 7g. Metadata-only reader (stat without read) vs writer changing size -> REFUSE
        with self.assertRaisesRegex(Refusal, "attr_"):
            self._run_pair(
                base_sha,
                m,
                lambda v: (v.stat("d1/a.txt"), v.write_file("d2/c.txt", b"saw-size")),
                lambda v: v.write_file("d1/a.txt", b"much longer content"),
            )

        # 7h. chmod on dir vs peer resolving file inside dir -> REFUSE
        with self.assertRaisesRegex(Refusal, "attr_"):
            self._run_pair(
                base_sha,
                m,
                lambda v: v.chmod_chown("d1", mode=0o700),
                lambda v: v.write_file("d1/new.txt", b"inside"),
            )

        # 7i. Dual rename of same file to different names -> REFUSE
        with self.assertRaisesRegex(Refusal, "name_|dual_rename"):
            self._run_pair(
                base_sha,
                m,
                lambda v: v.rename("d1/a.txt", "d2/a_left.txt"),
                lambda v: v.rename("d1/a.txt", "d2/a_right.txt"),
            )

    # ---- 7. Cross-branch ancestry cycle (both normal path and detached cycle defense) ----

    def test_08_cross_branch_ancestry_cycle(self):
        def seed(v: V2Volume):
            v.mkdir("x/a", parents=True)
            v.mkdir("y/b", parents=True)

        base_sha, m = self._make_base(seed)

        # Normal path-based cross-branch cycle -> caught by 5-axis name conflict
        with self.assertRaises(Refusal):
            self._run_pair(
                base_sha,
                m,
                lambda v: v.rename("x/a", "y/b/a"),
                lambda v: v.rename("y/b", "x/a/b"),
            )

        # Even if both branches had open dirfds (no lookup of peer's parent path) -> caught by cycle/orphan check!
        base = self.store.get_root(base_sha)
        rep = verify_root(self.store, base_sha)
        dx, da = rep.paths["x"]["id"], rep.paths["x/a"]["id"]
        dy, db = rep.paths["y"]["id"], rep.paths["y/b"]["id"]

        l_root = copy.deepcopy(base)
        l_root["parent"] = base_sha
        del l_root["nodes"][dx]["entries"]["a"]
        l_root["nodes"][db]["entries"]["a"] = da
        l_sha = self.store.put_root(l_root)
        l_tr = {
            "profile": PROFILE_V2, "side": "left", "manifest_sha256": digest(encode(m)),
            "base_root_sha256": base_sha, "point_id": m["points"]["left"], "root_sha256": l_sha,
            "complete": True, "dependency_tracking": "tracked",
            "reads_name": [[dx, "a"], [db, "a"]], "writes_name": [[dx, "a"], [db, "a"]],
            "reads_dir_listing": [], "writes_dir_membership": [dx, db],
            "reads_id": [dx, da, db], "writes_id": [],
            "reads_content": [], "writes_content": [], "reads_attr": [], "writes_attr": [],
        }

        r_root = copy.deepcopy(base)
        r_root["parent"] = base_sha
        del r_root["nodes"][dy]["entries"]["b"]
        r_root["nodes"][da]["entries"]["b"] = db
        r_sha = self.store.put_root(r_root)
        r_tr = {
            "profile": PROFILE_V2, "side": "right", "manifest_sha256": digest(encode(m)),
            "base_root_sha256": base_sha, "point_id": m["points"]["right"], "root_sha256": r_sha,
            "complete": True, "dependency_tracking": "tracked",
            "reads_name": [[dy, "b"], [da, "b"]], "writes_name": [[dy, "b"], [da, "b"]],
            "reads_dir_listing": [], "writes_dir_membership": [dy, da],
            "reads_id": [dy, db, da], "writes_id": [],
            "reads_content": [], "writes_content": [], "reads_attr": [], "writes_attr": [],
        }

        out_rep = {}
        with self.assertRaisesRegex(Refusal, "ancestry_cycle_or_orphan"):
            merge_roots(self.store, m, l_sha, r_sha, l_tr, r_tr, out_rep)
        self.assertEqual(out_rep["storage_verdict"], "refused")

    # ---- 8. Unsupported features & untracked/incomplete/tampered trace refusals ----

    def test_09_unsupported_features_and_untracked_refusals(self):
        base_sha, m = self._make_base(lambda v: v.write_file("a.txt", b"1"))
        v = V2Volume(self.store, base_sha, side="left")
        with self.assertRaises(Refusal):
            v.symlink("a.txt", "sym")
        with self.assertRaises(Refusal):
            v.hardlink("a.txt", "hard")
        with self.assertRaises(Refusal):
            v.setxattr("a.txt", "user.test", b"val")
        with self.assertRaises(Refusal):
            v.setacl("a.txt", "u::rwx")
        with self.assertRaises(Refusal):
            v.mknod("devnull", 0o666)
        with self.assertRaises(Refusal):
            v.chmod_chown("a.txt", mode=0o4755)

        # Untracked branch & coverage_unknown MUST be refused
        ul = V2Volume(self.store, base_sha, side="left", tracked=False)
        ul.write_file("l.txt", b"L")
        ul_sha, ul_tr = ul.seal(m)
        rv = V2Volume(self.store, base_sha, side="right")
        rv.write_file("r.txt", b"R")
        r_sha, r_tr = rv.seal(m)

        rep = {}
        with self.assertRaisesRegex(Refusal, "unknown"):
            merge_roots(self.store, m, ul_sha, r_sha, ul_tr, r_tr, rep)

        # Incomplete trace refused
        lv = V2Volume(self.store, base_sha, side="left")
        lv.write_file("l.txt", b"L")
        l_sha, l_tr = lv.seal(m)
        bad_tr = copy.deepcopy(l_tr)
        bad_tr["complete"] = False
        with self.assertRaisesRegex(Refusal, "incomplete"):
            merge_roots(self.store, m, l_sha, r_sha, bad_tr, r_tr, {})

        # coverage_unknown refused
        bad_tr = copy.deepcopy(l_tr)
        bad_tr["dependency_tracking"] = "coverage_unknown"
        with self.assertRaisesRegex(Refusal, "coverage_unknown"):
            merge_roots(self.store, m, l_sha, r_sha, bad_tr, r_tr, {})

        # Tampered trace omitting a content write refused
        bad_tr = copy.deepcopy(l_tr)
        bad_tr["writes_id"] = []
        with self.assertRaisesRegex(Refusal, "unaccounted"):
            merge_roots(self.store, m, l_sha, r_sha, bad_tr, r_tr, {})


if __name__ == "__main__":
    unittest.main()
