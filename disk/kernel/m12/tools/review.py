"""Independent checks of M12's custom EFI route and the matched workload."""
import json
import math
from pathlib import Path
import re
import statistics

from device import require
from merge import digest, load

MIB = 1024 * 1024
CUSTOM = "custom-route-pass"


def pin(path):
    return path.read_text().split()[0]


def check_boot(rec, console, size, *, live):
    """Check the actual Linux root announcement before the application's own log."""
    dev = rec["root_dev"]
    require(rec["exe_size"] == size and rec["pid"] == 1 and rec["pid1_comm"] == "eval",
            "wrong native init process")
    blocks = rec["block_devices"]
    require(len(blocks) == 2 and {b["name"]: b["bytes"] for b in blocks}
            == {"vda": 40*MIB, "vdb": 64*MIB}, "wrong EFI/root device inventory")
    require(len({b["dev"] for b in blocks}) == 2 and
            any(b["name"] == "vdb" and b["dev"] == dev for b in blocks), "root is not vdb")
    cmd = rec["proc_cmdline"]
    require({"root=/dev/vdb", "ro", "rootfstype=tributary_stable", "init=/srv/app/eval"}
            <= set(cmd.split()), "wrong kernel command line")
    root = rec["root_mountinfo_line"]
    require(root.split()[2] == dev and " - tributary_stable " in root
            and "build_id=m12-ro-mmap-v1" in root, "root mount identity mismatch")
    mounts = rec["full_mountinfo"].splitlines()
    require(mounts.count(root) == 1 and all(m == root or m.split()[4] in ("/proc", "/sys", "/dev")
                                             for m in mounts), "unexpected mount over native root")
    markers = ["Kernel command line: " + cmd,
               f"VFS: Mounted root (tributary_stable filesystem) readonly on device {dev}.",
               "Run /srv/app/eval as init process", "M12_BOOT_RECORD_BEGIN"]
    pos = -1
    for marker in markers:
        pos = console.find(marker, pos + 1)
        require(pos >= 0, f"missing or out-of-order kernel boot evidence: {marker}")
    records = re.findall(r"M12_BOOT_RECORD_BEGIN\n(\{.*?\})\nM12_BOOT_RECORD_END", console, re.S)
    require(records and all(json.loads(r) == rec for r in records), "inconsistent boot records")
    if live:
        require(len(records) == 1, "duplicate consumer record")


def check_chain(run, s, pm, events, down, booted):
    ev = run / "evidence"
    require(s["classification"] == CUSTOM and
            s["claim_scope"] == "native_root_custom_efi_kernel_builtin_tributary_stable"
            and s["consumer_boot_kind"] == "efi", "custom EFI boot labelled as another route")
    require((ev / "status.txt").read_text().strip() == "complete exit 0", "incomplete run")
    for fn, key in [("bootx64_efi","bootx64_efi_sha256"), ("esp_boot_img","esp_bootstrap_sha256"),
                    ("eval","eval_sha256")]:
        require(pin(ev / (fn + ".sha256")) == s[key], f"wrong {fn} artifact digest")
    require("CONFIG_TRIBUTARY_STABLE=y" in (ev/"custom_kernel_config.diff").read_text(),
            "missing built-in filesystem config")
    require((run/"receipt").is_file() and (run/(s["run_id"]+"-w0.created")).is_file(),
            "missing writer stop evidence")

    def one(**match):
        rows = [e for e in events if all(e.get(k) == v for k,v in match.items())]
        require(len(rows) == 1, f"missing or duplicate event {match}")
        return rows[0]

    header = one(run_id=s["run_id"], version=s["virtax_version"])
    for key in ("bootx64_efi_sha256","esp_bootstrap_sha256","driver_ko_sha256","eval_sha256","base_image_sha256"):
        require(header[key] == s[key], f"header mismatch: {key}")
    probe = load(ev/"driver_probe.json")
    one(driver_probe=probe)
    require(probe["ok"] is True and probe["ko_sha256"] == s["driver_ko_sha256"], "branch driver mismatch")
    seed = one(point=pm["seed_point_id"], of=one(started="m12-seed")["id"])
    require(seed["disks"]["boot"] == pm["seed_boot_disk_id"] == s["seed_boot_disk_id"], "wrong seed")
    writer = one(started="m12-writer",worker="worker-0")
    machines = [e["id"] for e in events if "started" in e]
    require(len(machines) == len(set(machines)), "reused machine")
    for name in ("arithmetic","unseen","conflict","cached_write_skew","missing_trace","mismatch"):
        ws = ev/"workspaces"/name
        require(load(ws/"manifest.json")["points"]["base"] == seed["point"], "manifest parent drift")
        for side in ("left","right"):
            b = pm["workspaces"][name][side]
            m = one(started="m12-"+name.replace("_","-")+"-"+side, id=b["machine_id"], worker=b["worker"])
            ready = one(workspace=name, side=side, child=m["id"], parent=seed["point"], worker=b["worker"])
            shot = one(point=b["point_id"], of=m["id"])
            seal = one(sealed_native_branch=name, side=side, point=shot["point"], worker=b["worker"],
                       image_sha256=b["image_sha256"])
            got = one(received=name+"_"+side, digest=b["image_sha256"])
            require(shot["disks"]["data"] == b["disk_id"] == got["from"], "branch disk mismatch")
            require(seed["t"] <= m["t"] <= b["ready_utc"] <= ready["t"] <= shot["t"] <= seal["t"]
                    <= got["t"] < down, "branch chronology mismatch")
            if name == "unseen":
                require(ready["t"] < pm["workspaces"][name]["unseen_chosen_utc"] < shot["t"],
                        "names chosen outside the branch window")
            if (name, side) != ("missing_trace","right"):
                rec = load(ws/(side+".receipt.json"))
                require(seal["mountinfo"] == rec["mount_policy"]["mountinfo"]
                        and "epoch_id=" + rec["epoch_id"] in seal["mountinfo"].split(","),
                        "mount receipt mismatch")
                if name == "cached_write_skew":
                    require(rec["telemetry"]["cache_page_hits"] > 0, "missing cached observation")

    names = set(booted) | {"esp_bootstrap"}
    for key, expected in (("published", names), ("pre_boot_verified", names),
                          ("cold_boot_native_root_verified", set(booted))):
        require(sorted(e[key] for e in events if key in e) == sorted(expected), f"wrong set of {key}")
    require(sum(e.get("started","").startswith("boot-") for e in events) == len(booted),
            "unexpected consumer")
    disks = {}
    for name in sorted(names):
        pub = one(published=name, worker="worker-0", ready=True)
        shot = one(point=pub["point"], of=writer["id"])
        disk = disks[name] = pub["disk"]
        if name == "esp_bootstrap":
            sha = s["esp_bootstrap_sha256"]
            require(disk == pm["esp_bootstrap_disk_id"] and sha == pm["esp_bootstrap_sha256"],
                    "ESP point mismatch")
        else:
            sha = s["cases"][name]["image_sha256"]
            require(disk == s["cases"][name]["published_disk_id"], "wrong published root")
        require(pub["size"] == (40 if name == "esp_bootstrap" else 64)*MIB and
                pub["digest"] == sha and disk == shot["disks"][name], "frozen disk mismatch")
        read = one(pre_boot_verified=name, worker="worker-1", from_disk=disk, sha256=sha)
        require(shot["t"] <= pub["t"] < down < read["t"], "publication and readback out of order")
    used = set(disks.values())
    require(len(used) == len(names), "duplicate frozen disk")
    for name in booted:
        case = s["cases"][name]
        provider = case["consumer"]["provider"]
        rec = case["consumer"]["boot_record"]
        require(provider["cloned_from_disk_id"] == disks[name]
                and provider["esp_cloned_from_disk_id"] == disks["esp_bootstrap"], "wrong clone source")
        for role, key in (("boot","esp_disk_id"),("root","native_root_disk_id")):
            disk = provider[key]
            require(disk not in used and any(d["disk"] == disk and d["kind"] == "block" and
                    d["name"] == role and d["boot"] is (role == "boot") for d in provider["devices"]),
                    "duplicate or incorrectly assigned device")
            used.add(disk)
        start = one(started="boot-"+name.replace("_","-"), id=provider["machine_id"], worker="worker-1")
        done = one(cold_boot_native_root_verified=name, machine_id=start["id"], boot_id=rec["boot_id"],
                   app_ok=rec["app_ok"], promotion_verdict=case["promotion_verdict"])
        require(done["app_result"] == (rec["app_result"]["result"] if rec["app_ok"] else None),
                "consumer result mismatch")
        for source in (name,"esp_bootstrap"):
            require(one(pre_boot_verified=source)["t"] <= provider["started_utc"] <= start["t"] <= done["t"],
                    "consumer chronology mismatch")


def check_probe(path, probe):
    require(probe["classification"] == CUSTOM and all(probe[k] is True for k in
            ("qemu_uefi_passed","step2_passed","virtax_efi_passed","m12_driver_1000_pairs_passed")),
            "incomplete custom boot probe")
    step = load(path/"step2_ro_exec.json")
    require(step["image_unchanged_after_tests"] and step["ro_exec_recorded_eval_slot_read"]
            and step["step2_passed"] and step["ro_exec_record"]["app_result"]["result"] == 25,
            "execution probe failed")
    require(step["refusals"]["rw_cached_exec_refused"] is True, "unexpected writable mount exec")
    for k in ("rw_cached_map_private","rw_cached_map_shared","ro_uncached_map_private","ro_nonstrict_map_private"):
        r = step["refusals"][k]
        require(r["refused"] is True and r["errno"] == 95, "mapping restriction drift")
    efi = load(path/"virtax_efi_probe.json")
    require(efi["passed"] is True and efi["classification"] == CUSTOM and
            efi["stock_oci_negative"] == load(path/"stock_oci_negative.json") == probe["stock_oci_negative"],
            "probe route mismatch")
    require(efi["esp_bootstrap_disk_sha256"] == probe["esp_boot_img_sha256"] == pin(path/"esp_boot_img.sha256")
            and efi["native_root_disk_sha256"] == pin(path/"probe_native_root.sha256")
            and probe["bootx64_efi_sha256"] == pin(path/"bootx64_efi.sha256"), "probe artifact mismatch")
    for fn in ("virtax_efi_boot.log","qemu_uefi_boot.log"):
        log = (path/fn).read_text(errors="replace")
        m = re.search(r"M12_BOOT_RECORD_BEGIN\n(\{.*?\})\nM12_BOOT_RECORD_END", log, re.S)
        require(m is not None,"probe log missing")
        rec = json.loads(m.group(1))
        check_boot(rec, log, probe["eval_size"], live=False)
        require(rec["exe_sha256"] == probe["eval_sha256"] and rec["app_result"]["result"] == 25,
                "probe evaluation drift")
        if fn.startswith("virtax"):
            require(rec == efi["boot_record"] and rec["boot_id"] == probe["virtax_efi_boot_id"],
                    "EFI probe identity drift")


def check_bench(runs, bench):
    folder = runs/"m12-bench-001"
    root = Path(__file__).resolve().parents[3]
    env = load(folder/"bench_env.json")
    for name, key in (("tests/guest_suite.py","guest_suite_sha256"),("tools/bench.py","bench_py_sha256")):
        require(digest((root/"kernel/m12"/name).read_bytes()) == env[key], "benchmark source mismatch")
    require(env["driver_ko_sha256"] == pin(folder/"tributary_stable.ko.sha256")
            and pin(folder/"bzImage.sha256") ==
            "272533abfd9e03c438644331abd9390ddfda771116cf53d9ecd40c7c2d48ce50", "bench kernel mismatch")
    rows = list(map(json.loads,(folder/"raw_samples.jsonl").read_text().splitlines()))
    for r in rows:
        if r["workload"] != "mixed_workflow" or r["condition"] == "ext4_reference":
            continue
        times = [r[k+"_ms"] for k in ("setup","mount","workload","seal","conversion","publication","verification")]
        require(all(math.isfinite(x) and x >= 0 for x in times) and
                abs(sum(times[-2:])-r["merge_ms"]) < .003 and sum(times) <= r["elapsed_ms"] + .005,
                "mixed stage timings disagree")
    v2 = load(folder/"v2_separate.json")
    require(v2["repeats"] == len(v2["samples_ms"]) == 5 and v2["error"] is None and
            round(statistics.median(v2["samples_ms"]),3) == v2["p50_ms"], "v2 samples disagree")
    require(bench["total_samples"] == 900 and bench["performance_threshold_met"] is True,
            "published benchmark threshold not reproduced")
