"""Offline M11 review checks. All mutations operate on temporary data."""
import json
from pathlib import Path
import unittest
import tempfile

from device import Refusal
from kernel.m11.tests.reference import check_hands, expected_conflict
from kernel.m11.tests.workload_matrix import generate_seeded_pairs
from kernel.m11.tools.bench import verify_sample_grid, analyze_bench_dir
from kernel.m11.tools.live_checks import check_events
from kernel.m11.verify import POSITIVE_CONSUMER_CASES

from recording import extract


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.runs = extract("m11.tar.xz", Path(tmp.name))
        cls.live = cls.runs / "m11-live-001"
        cls.matrix = cls.runs / "m11-matrix-001"
        cls.bench = cls.runs / "m11-bench-001"

    def test_durable_output_is_read_back(self):
        from mounted import branch
        from merge import load, encode
        from stable import layout
        from stable.recorder import StableVolume
        from kernel.m11.tools.bench import publish_mixed
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            image = root / "seed"
            image.write_bytes(layout.init_image())
            ws = root / "ws"
            branch.init_workspace(image, ws, dirs=["", "srv", "srv/app", "etc", "etc/tributary"])
            manifest = load(ws / "manifest.json")
            for side, file, value, extra, byte in (
                    ("left", "srv/app/calc.lua", b"x * f + 1", "srv/app/l_extra.dat", b"L"),
                    ("right", "etc/tributary/factor.conf", b"factor=4", "etc/tributary/r_extra.dat", b"R")):
                path = ws / f"{side}.img"
                data = bytearray(path.read_bytes())
                vol = StableVolume(data)
                vol.write_file(file, value)
                vol.write_file(extra, byte * 1024)
                path.write_bytes(data)
                (ws / f"{side}.trace.json").write_bytes(encode(vol.build_trace(manifest, side, data)))
            self.assertGreater(publish_mixed(ws, root / "merged.img"), 0)
            self.assertEqual((root / "merged.img").stat().st_size, layout.IMAGE_SIZE)

    def test_previously_written_reports_remain_unchanged(self):
        path = self.bench / "raw_samples.jsonl"
        before = path.read_bytes()
        result = analyze_bench_dir(self.bench)
        self.assertFalse(result["conclusion"]["comparable_end_to_end"])
        self.assertFalse(result["performance_threshold_met"])
        self.assertEqual(path.read_bytes(), before)

    def test_duplicate_condition_with_same_count(self):
        rows = list(map(json.loads, (self.bench / "raw_samples.jsonl").read_text().splitlines()))
        verify_sample_grid(rows, 10)
        rows[-1] = rows[0]
        with self.assertRaises(Refusal):
            verify_sample_grid(rows, 10)

    def test_incomplete_timing_grid(self):
        rows = list(map(json.loads, (self.bench / "raw_samples.jsonl").read_text().splitlines()))
        with self.assertRaises(Refusal):
            verify_sample_grid([r for r in rows if r["workload"] != "small_update_fsync"], 10)

    def test_failed_cold_read(self):
        rows = list(map(json.loads, (self.bench / "raw_samples.jsonl").read_text().splitlines()))
        next(r for r in rows if r["workload"] == "cold_read_4k")["ok"] = False
        with self.assertRaises(Refusal):
            verify_sample_grid(rows, 10)

    def test_missing_hand_case(self):
        cases = json.loads((self.matrix / "hand_cases.json").read_bytes())["cases"]
        check_hands(cases)
        del cases["clean_remount_after_read"]
        with self.assertRaises(Refusal):
            check_hands(cases)

    def test_prewarmer_evidence_is_required(self):
        cases = json.loads((self.matrix / "hand_cases.json").read_bytes())["cases"]
        cases["cached_write_skew_negative_control"]["left_cache_page_hits"] = 0
        with self.assertRaises(Refusal):
            check_hands(cases)

    def test_expected_write_skew_blocks(self):
        pair = next(p for p in generate_seeded_pairs() if p["category"] == "conflict_write_skew_swap")
        self.assertEqual(expected_conflict(pair),
                         "left_writes_right_reads at block 14128, right_writes_left_reads at block 7488")

    def test_live_event_binding(self):
        summary = json.loads((self.live / "summary.json").read_bytes())
        pm = json.loads((self.live / "evidence/point_map.json").read_bytes())
        events = list(map(json.loads, (self.live / "evidence/events.jsonl").read_text().splitlines()))
        stop = next(e for e in events if e.get("dead"))
        check_events(self.live, summary, events, pm, stop, POSITIVE_CONSUMER_CASES)
        for key in ("pre_boot_verified", "consumer_verified", "received", "sealed_native_branch"):
            bad = events.copy()
            bad.remove(next(e for e in events if key in e))
            with self.subTest(key=key), self.assertRaises(Refusal):
                check_events(self.live, summary, bad, pm, stop, POSITIVE_CONSUMER_CASES)

    def test_fake_consumer_observation(self):
        summary = json.loads((self.live / "summary.json").read_bytes())
        pm = json.loads((self.live / "evidence/point_map.json").read_bytes())
        events = list(map(json.loads, (self.live / "evidence/events.jsonl").read_text().splitlines()))
        stop = next(e for e in events if e.get("dead"))
        summary["cases"]["arithmetic_merged"]["consumer"]["observation"]["ro_enforced"] = False
        with self.assertRaises(Refusal):
            check_events(self.live, summary, events, pm, stop, POSITIVE_CONSUMER_CASES)
