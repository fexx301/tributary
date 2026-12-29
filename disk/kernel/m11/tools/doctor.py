"""Verify the Linux/virtax module compatibility probe from M11."""
import json
from pathlib import Path

PINNED_VIRTAX_VERSION = "0.1.21"
PINNED_KERNEL_RELEASE = "6.18.66"
PINNED_BZIMAGE_SHA256 = "272533abfd9e03c438644331abd9390ddfda771116cf53d9ecd40c7c2d48ce50"


def verify_probe_evidence(out_dir: Path) -> dict | None:
    """Validate collected M11.0 probe evidence (QEMU/KVM 6.18.66 + Virtax 0.1.21) if present."""
    probe_json = out_dir / "probe_summary.json"
    if not probe_json.is_file():
        return None
    data = json.loads(probe_json.read_text(encoding="utf-8"))
    checks = {
        "kernel_release_matches": data.get("kernel_release") == PINNED_KERNEL_RELEASE,
        "bzimage_sha256_matches_pin": data.get("bzimage_sha256") == PINNED_BZIMAGE_SHA256,
        "qemu_kvm_probe_passed": bool(data.get("qemu_kvm", {}).get("passed")),
        "virtax_oci_probe_passed": bool(data.get("virtax_oci", {}).get("passed")),
        "virtax_guest_kernel_matches": data.get("virtax_oci", {}).get("uname_r") == PINNED_KERNEL_RELEASE,
        "no_forced_loading": not bool(data.get("forced_loading", False)),
    }
    data["doctor_checks"] = checks
    data["m11_0_gate_passed"] = (
        checks["kernel_release_matches"]
        and checks["bzimage_sha256_matches_pin"]
        and checks["qemu_kvm_probe_passed"]
        and checks["virtax_oci_probe_passed"]
        and checks["virtax_guest_kernel_matches"]
        and checks["no_forced_loading"]
    )
    return data
