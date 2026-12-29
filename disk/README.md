# Boot the merge

**Which answer would tell you both edits survived?** The program starts with `6 × 2`. On one virtax machine we add one to the result. On another we change the multiplier to four. Neither machine has a program that prints 25.

We stopped the server that published the disks. On the other server, a fresh machine printed **[25](evidence/arithmetic_merged.log)** at startup.

## Three experiments, three boot paths

| Run | What the guest used | Offline check from the repo root |
| --- | --- | --- |
| [M10 · In the film](#try-it-on-a-laptop) | FUSE-tracked file changes assembled into an ext4 root | `python3 -B disk/replay.py` |
| [M11 · Native data](kernel/README.md#where-the-read-went) | Stock virtax guest plus a native secondary volume | `python3 -B disk/native.py` |
| [M12 · Native root](kernel/README.md#read-the-kernel-log) | Custom kernel on an EFI disk and the merged native filesystem at `/` | `python3 -B disk/native.py` |

Each run started six fresh consumers. The two native runs share one replay command. The rest of this page follows the filmed ext4 run.

## Try it on a laptop

From the repository root, with Python 3.12 or newer on macOS or Linux, run

```sh
python3 -B disk/replay.py
```

[![Recorded terminal run showing six verified boots, two promoted disks, one refusal and one quarantine.](evidence/replay.gif)](evidence/replay.cast)

No install, root access, network, KVM or cloud account is needed. The replay uses temporary files. It recomputes the merges, reconstructs the six 64 MiB ext4 images and checks the records from the real boots. It never mounts or executes a captured image. Use `--json` for the full image digests and boot IDs.

| Case | What the guest did | What became active |
| --- | --- | --- |
| `arithmetic_base` | Printed 12 | Control |
| `arithmetic_left` | Printed 13 with the new formula | Control |
| `arithmetic_right` | Printed 24 with the new configuration | Control |
| `arithmetic_merged` | Printed **25** | This image |
| `unseen_merged` | Loaded a new module and configuration and printed **68**. The deleted file stayed gone. | This image |
| `conflict` | No guest started. Both branches changed the same file. | Previous image |
| `mismatch_merged` | Booted, then rejected a zero multiplier and reported status 3 | Previous image |

The last two cases are different. Two writers changed `factor.conf` to 7 and 9. The merger refused to pick one. In the last case, one writer made the program require a positive multiplier and the other set it to zero. The two changes were in different files. The filesystem was sound. Only running the application caught the mistake. The image that printed 68 stayed active.

## Follow one run

On 27 December 2026 we used two KVM workers on Google Cloud with virtax 0.1.21. The controller hosted the storage pool. All times below are UTC.

1. **Fork.** Both machines started from copies of the same clean point. Ordinary shell commands wrote files through [a Linux FUSE mount](v2/fs.py). In the second pair we waited until both machines were ready to choose the names `scale_564b38fd.lua` and `cfg_564b38fd.conf`. The result was `6 × 9 + 14`.
2. **Merge.** Each [branch](v2/branch.py) sealed a tree and a record of its reads and writes. The [merger](v2/merger.py) takes the common ancestor, two trees, their lineage and the traces. It checks for conflicts over names, directory listings, file identities, contents and metadata. It gets no shell commands. An absent name matters too. A decision based on a file being missing can go stale if the other branch creates it.
3. **Build.** The [assembler](machine/m10/assemble.py) recomputed the candidate, checked it against the recorded digest, then put the two tracked subtrees and a fixed Lua runtime on a new ext4 disk. The [tree checker](v2/checker.py) and [ext4 reader](machine/m10/ext4_inspect.py) let you compare paths, modes, owners and bytes across the two formats.
4. **Stop.** At 23:48:48.947 virtax reported the publishing worker dead after [Google Cloud stopped it](evidence/receipt). The storage host stayed up. A helper on the other worker hashed a separate copy of each frozen disk before the consumers started.
5. **Boot.** At 23:48:57.271 the controller requested the first consumer. Six new guests used six different kernel boot IDs. Each started [`/box selftest`](machine/m10/box.c) as PID 1. The [startup test](machine/m10/runner.lua) compiled the Lua from disk and read its configuration. The controller collected logs without sending the consumer any code, input or expected result.

In the [merged guest log](evidence/arithmetic_merged.log), compare `root_mount`, `srv_app_mount` and `etc_tributary_mount`. All three resolve to `/dev/vda` at `253:0`. The kernel command line also mentions `pmem0`. Virtax supplies the kernel and its read-only platform image, visible at `/virtax`. The application root was the guest's sole virtio disk. The recorded clone source comes from the controller. The provider's `boot_disk_from` field was empty.

## Where the guarantee ends

The [OpenMP library](../guest/tributary.c) merges memory during a running program. This experiment merges persistent files under `/srv/app` and `/etc/tributary` and cold-starts a new program. They are separate paths. Installing the OpenMP library does not enable disk merging.

The recorder relies on a clean start, a trusted mount and declared workloads. For example, a read outside the mount is invisible to the recorder. Known gaps in coverage block automatic promotion. Even two independent creates under the same parent can be refused when they change its directory link count. We make no general claim about arbitrary writable operating systems, databases, RAM, external effects or failure of the storage host.

## Inspect the evidence

The [controller](capture/live.mjs.md), [guest helper](capture/guest.py.md) and [assembly driver](capture/stage_merge_assemble.py.md) are source records from a disposable cluster. The replay compares all 15 recorded source digests, including these three. The controller clears its test cluster at startup. Keep these records for inspection only.

The [live archive](evidence/live.tar.xz) holds the original event stream, branch snapshots, block deltas and raw startup logs. The [local control](evidence/local.tar.xz) ran in a chroot. The verifier must distinguish the two. You can [check the digests](evidence/SHA256SUMS) and inspect the events directly.

```sh
cd disk
(cd evidence && shasum -a 256 -c SHA256SUMS)
tar -xOf evidence/live.tar.xz evidence/events.jsonl
python3 -B -m unittest discover -v
```

To exercise the merger on new data, the next command creates a tree with 10,030 files, edits a 100 MiB file across chunk boundaries and runs 1,000 pairs of changes. The seed below gave 400 accepted pairs and 600 expected refusals. The test compares accepted results with both serial orders. The output directory holds the evidence for that run.

```sh
out=$(mktemp -d)
python3 -B -m v2.gate_scale --out "$out" --seed 20261227
```

On Linux with e2fsprogs, `python3 -B -m machine.m10.inspect_linux` checks all six reconstructed images with `e2fsck -fn` and `debugfs`. The [disk workflow](../.github/workflows/disk.yml) runs these checks alongside the [offline verifier](machine/m10/verify.py).

The captured launcher includes [Lua 5.4.8](machine/m10/LUA-LICENSE.txt) and [musl](machine/m10/MUSL-COPYRIGHT.txt).
