"""Bind the public claims to the native guest's captured events and receipts."""
from device import require
from merge import load


def check_events(run, summary, events, pm, stop, booted):
    ev = run / "evidence"

    def one(**fields):
        matches = [e for e in events if all(e.get(k) == v for k, v in fields.items())]
        require(len(matches) == 1, f"missing or duplicate event: {fields}")
        return matches[0]

    require((ev / "status.txt").read_text().strip() == "complete exit 0", "incomplete cloud run")
    require((run / "receipt").is_file() and (run / (summary["run_id"] + "-w0.created")).is_file(),
            "missing external writer evidence")
    driver = summary["driver_ko_sha256"]
    one(run_id=summary["run_id"], driver_ko_sha256=driver, version=summary["virtax_version"])
    probe = load(ev / "driver_probe.json")
    require(probe == one(driver_probe=probe)["driver_probe"] and probe["ok"] is True
            and probe["ko_sha256"] == driver, "driver identity mismatch")
    seed = one(point=pm["seed_point_id"], of=one(started="m11-seed")["id"])
    require(pm["seed_boot_disk_id"] == seed["disks"]["boot"], "wrong seed boot disk")
    writer = one(started="m11-writer", worker="worker-0")
    machine_ids = [e["id"] for e in events if "started" in e]
    require(len(machine_ids) == len(set(machine_ids)), "reused machine ID")
    for name in ("arithmetic", "unseen", "conflict", "cached_write_skew", "missing_trace", "mismatch"):
        folder = ev / "workspaces" / name
        manifest = load(folder / "manifest.json")
        require(manifest["points"]["base"] == seed["point"], "manifest uses a different seed")
        for side in ("left", "right"):
            b = pm["workspaces"][name][side]
            worker = b["worker"]
            start = one(started="m11-" + name.replace("_", "-") + "-" + side, worker=worker, id=b["machine_id"])
            ready = one(child=start["id"], workspace=name, side=side, worker=worker, parent=seed["point"])
            snap = one(point=b["point_id"], of=start["id"])
            seal = one(sealed_native_branch=name, side=side, worker=worker,
                       point=b["point_id"], image_sha256=b["image_sha256"])
            read = one(received=name + "_" + side, digest=b["image_sha256"])
            require(read["from"] == snap["disks"]["data"] == b["disk_id"], "branch disk ID mismatch")
            # The controller samples ready_utc immediately before logging the child.
            require(start["t"] <= b["ready_utc"] <= ready["t"] <= snap["t"]
                    <= seal["t"] <= read["t"] < stop["t"], "branch chronology mismatch")
            if name == "unseen":
                require(ready["t"] < pm["workspaces"][name]["unseen_chosen_utc"] < snap["t"], "names chosen after capture")
            if (name, side) == ("missing_trace", "right"):
                continue
            receipt = load(folder / (side + ".receipt.json"))
            require(receipt["mount_policy"]["mountinfo"] == seal["mountinfo"]
                    and "epoch_id=" + receipt["epoch_id"] in seal["mountinfo"].split(","),
                    "branch mount receipt mismatch")
            if name == "cached_write_skew":
                require(receipt["telemetry"]["cache_page_hits"] > 0, "missing live cache hit")

    for k in ("published", "pre_boot_verified", "consumer_verified"):
        require(sorted(e[k] for e in events if k in e) == sorted(booted), f"wrong {k} event set")
    require(len([e for e in events if e.get("started","").startswith("cons-")]) == len(booted),
            "wrong number of consumer machines")
    for name in booted:
        case = summary["cases"][name]
        provider = case["consumer"]["provider"]
        obs = case["consumer"]["observation"]
        logged = load(ev / "consumer_logs" / (name + ".json"))
        require(obs == logged and obs["driver_ko_sha256"] == driver and obs["ro_enforced"] is True
                and obs["kernel_release"] == probe["uname_r"], "consumer log or kernel mismatch")
        mount = obs["mountinfo"].split()
        require(mount[2] == obs["device_major_minor"] and mount[mount.index("-")+2] == obs["device_path"],
                "wrong native consumer device")
        disk = case["published_disk_id"]
        require(provider["cloned_from_disk_id"] == disk != provider["data_disk_id"], "wrong clone source")
        pub = one(published=name, ready=True, worker="worker-0", digest=case["image_sha256"], disk=disk)
        shot = one(point=pub["point"], of=writer["id"])
        require(shot["disks"][name] == disk, "writer snapshot mismatch")
        read = one(pre_boot_verified=name, worker="worker-1", from_disk=disk, sha256=case["image_sha256"])
        start = one(started="cons-"+name.replace("_","-"), worker="worker-1", id=provider["machine_id"])
        finish = one(consumer_verified=name, machine_id=start["id"], boot_id=obs["boot_id"],
                     app_ok=obs["app_ok"], app_result=obs["app_result"], promotion_verdict=case["promotion_verdict"])
        require(shot["t"] <= pub["t"] < stop["t"] < read["t"] <= provider["started_utc"]
                <= start["t"] <= finish["t"], "wrong order of publication, stop, readback or consumption")
