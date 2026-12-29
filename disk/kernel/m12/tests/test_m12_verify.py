"""Offline M12 Verifier & Benchmark Tamper-Resistance Unit Tests.

All mutations operate strictly on temporary copies. Never modifies real runs or reviewed M11 files.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal
from recording import extract
from kernel.m12.tools.bench import analyze_bench_dir
from kernel.m12.verify import verify_live_native_root


class TestM12VerifierAndBench(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.runs = extract("m12.tar.xz", Path(tmp.name))
        cls.bench = cls.runs / "m12-bench-001"

    def test_verify_py_has_zero_fuse_vm_cloud_imports(self):
        tree = ast.parse((ROOT_DIR / "kernel" / "m12" / "verify.py").read_text(encoding="utf-8"))
        banned = {"pyfuse3", "fuse", "subprocess", "google", "gcloud", "paramiko", "ctypes", "fcntl"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], banned)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], banned)

    def test_m12_bench_read_only_and_rejects_unmatched(self):
        self.assertTrue((self.bench / "raw_samples.jsonl").is_file())
        before = (self.bench / "raw_samples.jsonl").read_bytes()
        rep1 = analyze_bench_dir(self.bench, repeats=20, save=False)
        rep2 = analyze_bench_dir(self.bench, repeats=20, save=False)
        self.assertEqual((self.bench / "raw_samples.jsonl").read_bytes(), before)
        self.assertTrue(rep1["gate_passed"] and rep2["gate_passed"])
        self.assertEqual(rep1["total_samples"], 900)
        self.assertTrue(rep1["performance_threshold_met"])

        with tempfile.TemporaryDirectory() as td:
            b = Path(td) / "bench"
            shutil.copytree(self.bench, b)
            env = json.loads((b / "bench_env.json").read_text())
            env["mixed_pipeline"] = "unmatched"
            (b / "bench_env.json").write_text(json.dumps(env))
            bad = analyze_bench_dir(b, repeats=20, save=False)
            self.assertFalse(bad["gate_passed"])
            self.assertFalse(bad["performance_threshold_met"])

    def test_live_native_root_rejects_all_required_mutations(self):
        with tempfile.TemporaryDirectory() as td:
            base = self.runs / "m12-live-001"
            res = verify_live_native_root(base, require_live=True, require_native_root=True)
            self.assertTrue(res["verified"])

            def _mutate(name, mutator):
                d = Path(td) / f"mut_{name}"
                shutil.copytree(base, d)
                s_p = d / "summary.json"
                s = json.loads(s_p.read_text())
                mutator(d, s)
                s_p.write_text(json.dumps(s, indent=2))
                with self.subTest(mutation=name), self.assertRaises(Refusal):
                    verify_live_native_root(d, require_live=True, require_native_root=True)

            # 1. Seed-root substitution
            def m_seed(d, s):
                c = s["cases"]["arithmetic_merged"]["consumer"]["provider"]
                c["native_root_disk_id"] = s["seed_boot_disk_id"]
                c["devices"][1]["disk"] = s["seed_boot_disk_id"]
            _mutate("seed_root_substitution", m_seed)

            # 2. Bind mount / second disk (exe_dev != root_dev)
            def m_bind(d, s):
                rec = s["cases"]["arithmetic_merged"]["consumer"]["boot_record"]
                rec["srv_app_dev"] = "0:99"
                (d / "evidence/boot_logs/arithmetic_merged.log").write_text(
                    f"M12_BOOT_RECORD_BEGIN\n{json.dumps(rec)}\nM12_BOOT_RECORD_END\n"
                )
            _mutate("bind_mount_second_disk", m_bind)

            # 3. Copied executable in tmpfs
            def m_tmpfs_exe(d, s):
                rec = s["cases"]["arithmetic_merged"]["consumer"]["boot_record"]
                rec["exe_realpath"] = "/tmp/eval"
                (d / "evidence/boot_logs/arithmetic_merged.log").write_text(
                    f"M12_BOOT_RECORD_BEGIN\n{json.dumps(rec)}\nM12_BOOT_RECORD_END\n"
                )
            _mutate("tmpfs_executable_copy", m_tmpfs_exe)

            # 4. Non-native root fstype (ext4 / fuse)
            def m_ext4(d, s):
                rec = s["cases"]["arithmetic_merged"]["consumer"]["boot_record"]
                rec["root_mountinfo_line"] = "1 1 253:16 / / ro,relatime - ext4 /dev/vdb ro"
                (d / "evidence/boot_logs/arithmetic_merged.log").write_text(
                    f"M12_BOOT_RECORD_BEGIN\n{json.dumps(rec)}\nM12_BOOT_RECORD_END\n"
                )
            _mutate("ext4_root_attribution", m_ext4)

            # 5. Duplicate boot_id
            def m_dup_boot(d, s):
                b0 = s["cases"]["arithmetic_base"]["consumer"]["boot_record"]["boot_id"]
                rec = s["cases"]["arithmetic_left"]["consumer"]["boot_record"]
                rec["boot_id"] = b0
                (d / "evidence/boot_logs/arithmetic_left.log").write_text(
                    f"M12_BOOT_RECORD_BEGIN\n{json.dumps(rec)}\nM12_BOOT_RECORD_END\n"
                )
            _mutate("duplicate_boot_id", m_dup_boot)

            # 6. Premature reader before worker-0 death
            def m_early(d, s):
                s["cases"]["arithmetic_base"]["consumer"]["provider"]["started_utc"] = "2026-12-28T22:59:00.000Z"
            _mutate("premature_reader", m_early)

            # 7. Active target overwritten by quarantined mismatch
            def m_active(d, s):
                s["active_promoted_case"] = "mismatch_merged"
                s["active_promoted_sha256"] = s["cases"]["mismatch_merged"]["image_sha256"]
            _mutate("active_target_overwritten", m_active)

            # 8. Local-only classification rejected when --require-live is set
            def m_local(d, s):
                s["classification"] = "local-only"
            _mutate("local_only_not_live", m_local)


if __name__ == "__main__":
    unittest.main()
