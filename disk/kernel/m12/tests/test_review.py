"""M12 replay must distinguish a native root from a later application mount."""
from pathlib import Path
import copy
import json
import tempfile
import shutil
import unittest

from device import Refusal
from merge import load
from kernel.m12.tools.review import check_boot, check_probe
from kernel.m12.verify import verify_live_native_root

from recording import extract


class Review(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.runs = extract("m12.tar.xz", Path(tmp.name))
        cls.live = cls.runs / "m12-live-001"

    def changed(self, modify):
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "run"
            shutil.copytree(self.live, run)
            data = load(run / "summary.json")
            modify(run, data)
            (run / "summary.json").write_text(json.dumps(data))
            with self.assertRaises(Refusal):
                verify_live_native_root(run, require_live=True)

    def test_stock_label(self):
        self.changed(lambda p,s: s.update(classification="stock-pass"))

    def test_different_root_source(self):
        def swap(p,s):
            a = s["cases"]["arithmetic_merged"]["consumer"]["provider"]
            a["cloned_from_disk_id"] = s["cases"]["arithmetic_left"]["published_disk_id"]
        self.changed(swap)

    def test_missing_esp_readback(self):
        def remove(p,s):
            e = p / "evidence/events.jsonl"
            e.write_text("".join(line for line in e.read_text().splitlines(True)
                                 if json.loads(line).get("pre_boot_verified") != "esp_bootstrap"))
        self.changed(remove)

    def test_missing_linux_mount(self):
        def erase(p,s):
            log = p / "evidence/boot_logs/arithmetic_base.log"
            log.write_text(log.read_text().replace("VFS: Mounted root", "unverified"))
        self.changed(erase)

    def test_false_device_inventory(self):
        record = load(self.live/"summary.json")["cases"]["arithmetic_base"]["consumer"]["boot_record"]
        log = (self.live / "evidence/boot_logs/arithmetic_base.log").read_text()
        check_boot(record, log, record["exe_size"], live=True)
        changed = copy.deepcopy(record)
        changed["block_devices"].append({"name":"vdc", "dev":"253:32", "bytes":67108864})
        with self.assertRaisesRegex(Refusal, "device inventory"):
            check_boot(changed, log, record["exe_size"], live=True)

    def test_relabelled_probe(self):
        d = self.runs / "m12-probe-001"
        probe = load(d / "probe_summary.json")
        check_probe(d, probe)
        probe["classification"] = "blocked"
        with self.assertRaises(Refusal):
            check_probe(d, probe)

    def test_wrong_reason(self):
        self.changed(lambda p,s: s["cases"]["cached_write_skew"].update(reason="no free space"))
