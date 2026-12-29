# A merge the block device almost got wrong

Two files say who's on duty. Both contain 1. Each worker checks that the other is on duty before setting its own file to 0.

| Execution | A | B |
| --- | ---: | ---: |
| A goes first, then B | 0 | 1 |
| B goes first, then A | 1 | 0 |
| Combine just the changed blocks from both copies | **0** | **0** |

The last row is a valid filesystem. It is also an answer neither order can produce. This is the reason we wrote a Linux filesystem that records reads **before** looking in the page cache.

## Replay it

From the repository root, use Python 3.12+ on macOS or Linux. These commands use the standard library and temporary files. They load no modules and start no VMs.

```sh
python3 -B disk/native.py
python3 -B disk/native.py --full --json
```

The first command checks the cached-read example, reconstructs both sets of six consumer volumes, checks their recordings and recalculates the matched benchmark. The second also checks 1,000 generated pairs for each driver. Allow a few minutes. Run `python3 -B disk/replay.py` for the [earlier ext4 experiment shown in the film](../README.md).

## Run it live

The replay reads recordings. To see the driver at work, build a kernel around it and boot that in virtual machines of your own. This needs Linux with KVM, 10 GB of free memory and, on Ubuntu 24.04 or later, these packages.

```sh
sudo apt install qemu-system-x86 flex bison bc libelf-dev libssl-dev musl-tools python3-pyfuse3 python3-trio fuse3
disk/kernel/build.sh /tmp/live
sudo python3 -B disk/kernel/live.py /tmp/live
```

[build.sh](build.sh) compiles Linux 6.18.66 with the M12 driver in it. [live.py](live.py) starts five machines with that kernel and leaves your own alone. The first runs the [guest suite](m12/tests/guest_suite.py) with 100 new random pairs of branches, repeats the cached-read control and merges two edits. The [offline checker](m11/tests/matrix.py) then goes over its records. Each of the other four boots from one volume as `/`, the last of them from the merged one.

[GitHub does the same](../../.github/workflows/disk.yml) with 200 pairs whenever something under `disk/` changes. This is one computer and no virtax. The runs on virtax are the ones that were recorded.

## Where the read went

In a deliberately prewarmed **lab control**, both files were in RAM before we started measuring. The device trace saw writes but no reads in that window. Each branch recorded a page-cache hit. Trusting the device trace alone would have allowed the impossible merge. We marked that incomplete window ineligible for promotion.

In the **supported run**, tracking starts before the workload. Each guest reads its peer twice. The first read reaches the device and the second hits the cache. The controller refuses the merge on blocks 14128 and 7488. The live run and the prewarmed lab control answer different questions.

- The [driver](m11/fs/tributary_stable.c) marks logical reads in `trib_cached_read_iter` and cached lookups in `trib_d_revalidate`. A directory listing observes every metadata slot.
- The [controller](m11/tools/controller.py) freezes each branch, drains outstanding work and binds cumulative read and write bitmaps to the image and its ancestor. Each bitmap occupies 2 KiB.
- The [generic merger](../stable/combiner.py) checks block changes and access sets. A write that overlaps a peer's write or read stops the merge. The controller can make that decision without parsing filenames or replaying edit scripts. It still needs the filesystem's evidence.
- A [separate checker](../stable/layout.py) verifies the result. A fresh guest then checks the application. A valid disk can still contain two incompatible edits.

## What actually booted

We recorded both runs on virtax 0.1.21. For each run, the controller waited for worker 0 to stop and virtax to report it dead. It checked the frozen disks from worker 1 before starting the consumers. The shared storage host stayed online.

| | M11 · Native data volume | M12 · Native root |
| --- | --- | --- |
| Guest | Stock OCI guest, Linux 6.18.66, external [filesystem module](m11/fs/) | EFI guest, custom Linux 6.18.66 with the [driver built in](m12/fs/) |
| Application files | Read-only secondary volume mounted after startup | Linux mounts the merged volume directly at `/` |
| Runtime | Guest helper starts the Lua check | The [33,864-byte evaluator](m12/eval/eval.c) on the native root runs as PID 1 |
| Controls and merge | 12, 13, 24 → **25** | 12, 13, 24 → **25** |
| Names chosen after both forks were ready | 6 × 17 + 10 = **112** | 6 × 8 + 15 = **63** |
| Failed startup check | Kept the image that printed 112 | Kept the image that printed 63 |
| Capture code | [Controller](../capture/m11/live.mjs.md) · [Guest](../capture/m11/guest.py.md) · [Merge](../capture/m11/stage_merge.py.md) | [Controller](../capture/m12/live.mjs.md) · [Guest](../capture/m12/guest.py.md) · [Merge](../capture/m12/stage_merge.py.md) |

In each run three other pairs produced **no candidate**. Both sides wrote the same setting, the two duty flags depended on one another, or a branch was missing its trace.

### Read the kernel log

The [M12 arithmetic console excerpt](../evidence/native-root.log) begins with these two events, separated by about 30 milliseconds.

```text
[    2.460626] VFS: Mounted root (tributary_stable filesystem) readonly on device 253:16.
[    2.490324] Run /srv/app/eval as init process
```

The firmware used a **40 MiB EFI disk** at `/dev/vda` for the kernel. The **64 MiB native root** at `/dev/vdb` held the executable, expression and configuration. All four device identities in the guest record resolve to `253:16`. There was no ext4 conversion, FUSE mount or post-start application injection. The stock OCI root attempt timed out. The successful route required the custom EFI kernel.

The driver permits private file mappings for execution on a strictly validated, cached, read-only mount. Writable branches still refuse mappings. The fixed directories and 60 KiB file cap explain why we used a tiny evaluator instead of the film's Lua launcher.

## What got faster

We timed both implementations on the **same v1 layout** in an eight-vCPU Linux KVM guest with loop devices backed by tmpfs. The workload starts two branches, reads files, checks an absent name, writes and syncs the changes, seals both branches, merges them and publishes a 64 MiB image. Both paths reopen and verify it with the [same publication code](m12/tools/bench.py).

| Implementation | Median time | Difference from Python FUSE |
| --- | ---: | ---: |
| Python FUSE, direct I/O | 6,506.24 ms | Baseline |
| M11 native, uncached | 4,181.99 ms | 35.72% less time |
| M11 native, cached | **4,154.25 ms** | **36.15% less time** |

Native cached took less time in **20 of 20 pairs**. Most of the difference came from mounting and sealing. Enabling caching reduced the native end-to-end median by **0.66%**. These numbers measure the complete implementations on this workload. They say little about long-lived mounts and do not measure boot time.

We discarded the earlier speed claim because only the FUSE path wrote and reverified the output. The [corrected harness](m12/tests/guest_suite.py) records 900 samples across five configurations and nine workloads. The matched comparison uses the M11 driver. The M12 kernel change concerns execution from the read-only root.

## Inspect the evidence

[The M11 archive](../evidence/m11.tar.xz) and [M12 archive](../evidence/m12.tar.xz) contain selected records from the reviewed experiments. The public copies omit infrastructure inventory and replace controller location details in the two live summaries. Raw guest logs, branch deltas, traces, point maps and benchmark samples remain available. The replay checks the source records without running the lab controllers. Compiled modules and EFI images are excluded. For the EFI disk the verifier checks the recorded build and readback hashes. It does not rebuild or execute the kernel.

```sh
cd disk
(cd evidence && shasum -a 256 -c SHA256SUMS)
tar -xOf evidence/m12.tar.xz m12-live-001/evidence/events.jsonl
tar -xOf evidence/m12.tar.xz m12-bench-001/raw_samples.jsonl
python3 -B -m unittest discover -v
```

We used the same 1,000-pair plan for both drivers. For **each** run the [reference model](m11/tests/reference.py) checks all 500 accepted image hashes and predicts all 500 refusals. Every category retains four pairs of branch images as deltas with their receipts, 48 full pairs per driver. Only those 48 pairs per driver can be replayed with both branch images and access records. The other rows provide outcome checks. The [M11](m11/verify.py) and [M12](m12/verify.py) checks validate consistency of the saved evidence. They cannot attest provider identity or recover omitted reads.

## Driver and format

The fixed layout maps each canonical path to one of 1,023 slots. Each slot owns a 4 KiB metadata block and fifteen 4 KiB payload blocks. The first 16 blocks are immutable. There is no shared allocator to reconcile. Different names can land in the same slot, in which case the operation or merge is refused. For example, both `app/col_16.dat` and `app/col_18.dat` map to block 15104. See [Linux build notes](LINUX.md) for the pinned guest environment.

These prototypes assume trusted workloads, immutable directories, isolated branch histories and complete access recording. The [file-tree implementation](../v2/merger.py) in the film supports a different layout with larger files and mutable directories. Installing the OpenMP library does not install any of these filesystems.
