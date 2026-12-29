<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="Tributary" src="docs/assets/logo-light.svg" width="380">
  </picture>
</h1>

<p align="center"><strong>virtax forks machines. Tributary puts the copies back together.</strong></p>

**[Merge memory](#six-servers).** G'MIC started on server 1 and finished on server 4. We [rebooted the original server](#when-the-programs-own-server-dies) while six servers cleaned up Earthrise. G'MIC ran unchanged and produced the same file as one server alone, byte for byte.

**[Merge files](#boot-the-merge).** One machine changed the code. Another changed the configuration. We built a disk from both edits and stopped the server that published it. A third machine booted from that disk on another server.

| What we tested | What happened |
| --- | --- |
| [G'MIC on six servers](results/2026-12-25-six-servers-filmed/summary.txt) | **33.8 s** for a job that took **116.4 s** on the fastest server alone |
| [Reboot of the original server](#when-the-programs-own-server-dies) | **82.5 s** including recovery, still **33.9 s** ahead of the fastest server alone |
| [OpenMP correctness](#we-attacked-it) | **7,554 runs** matched the reference answers, including loops that ran locally |
| [File merges](disk/README.md#inspect-the-evidence) | **1,000 pairs** of edits. 400 merges matched both serial orders. 600 conflicts were refused as expected. |
| [Cold boots on virtax](#a-native-linux-root) | **6 guests per experiment**. We booted an assembled ext4 root, tested a native data volume, then booted the merged filesystem itself with a custom EFI kernel. |
| [Native driver vs Python FUSE](disk/kernel/README.md#what-got-faster) | **36.15% less median time** for the same edit, seal, merge and verification workload. Native won 20 of 20 pairs. |
| [Bugs we reported in virtax](docs/virtax-notes.md) | The virtax team confirmed and fixed **all four**, in [0.1.21](https://github.com/boxd-sh/virtax/releases/tag/v0.1.21), [0.1.22](https://github.com/boxd-sh/virtax/releases/tag/v0.1.22) and [0.1.23](https://github.com/boxd-sh/virtax/releases/tag/v0.1.23). |

<p align="center">
  <a href="https://youtu.be/2mqexunWZFA"><b>Watch the film (3 min)</b></a> ·
  <a href="disk/README.md#try-it-on-a-laptop"><b>Watch the disk replay</b></a> ·
  <a href="#a-native-linux-root">Native root</a> ·
  <a href="#for-judges">For judges</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#use-it-on-a-cluster-of-yours">Run OpenMP</a>
</p>

## Boot the merge

Start with `6 × 2`. On the left machine, change the formula to add one. On the right, double the multiplier. The left prints 13. The right prints 24. **The new machine printed [25](disk/evidence/arithmetic_merged.log) on startup.** [Watch the disk experiment at 2:26](https://youtu.be/2mqexunWZFA?t=146).

[![The original prints 12. Editing the formula produces 13, editing the multiplier produces 24, and booting the merged disk produces 25.](disk/boot.svg)](disk/evidence/arithmetic_merged.log)

[Tributary Disk](disk/README.md) tracks what ordinary programs read and write under `/srv/app` and `/etc/tributary`. It checks the two histories, then [builds a fresh ext4 root](disk/machine/m10/assemble.py) with the merged files and a fixed runtime. The storage pool stayed up when we stopped the publishing worker. On the other worker, each guest ran `/box selftest` as PID 1 from its only application disk.

For the fifth boot, we picked two filenames only after the copies were running. One copy wrote a new Lua module, the other its configuration. The guest loaded both and printed **68** (`6 × 9 + 14`).

Two failures explain why we check twice. When both copies changed the multiplier, **the merger refused to build a disk**. When one required a positive multiplier and the other set it to zero, **the sixth disk booted but failed its startup check**. We kept the image that printed 68.

Run this from the repository root with Python 3.12 or newer on macOS or Linux.

```sh
python3 -B disk/replay.py
```

The replay recomputes the merges, reconstructs the six images and checks the recorded boots offline. [Follow the run from the two branch snapshots to the guest logs](disk/README.md#follow-one-run).

### A native Linux root

After the film we asked whether the storage layer could decide which blocks to merge. In one [prewarmed test](disk/kernel/README.md#where-the-read-went), **the device saw zero reads**. Both programs had read from cache. Combining their writes would have produced an answer impossible in either order.

We wrote a [Linux filesystem](disk/kernel/m11/fs/tributary_stable.c) that records those reads. A [controller](disk/stable/combiner.py) can then combine 4 KiB blocks without knowing a single filename. We tested that on a secondary volume in stock virtax guests (M11).

Then we built the [driver into a custom EFI kernel](disk/kernel/m12/fs/tributary_stable.c) and used the merged volume as the root itself (M12). A separate EFI disk supplied the kernel. On the other worker, [Linux printed these lines](disk/evidence/native-root.log) before the program printed 25.

```text
[    2.460626] VFS: Mounted root (tributary_stable filesystem) readonly on device 253:16.
[    2.490324] Run /srv/app/eval as init process
```

Run `python3 -B disk/native.py` to [check both native experiments](disk/kernel/README.md) and the matched benchmark offline. No kernel module is loaded. To see the driver itself at work, [build Linux around it and boot that](disk/kernel/README.md#run-it-live) in virtual machines of your own. GitHub does so [on each change](.github/workflows/disk.yml).

## Six servers

<p align="center"><a href="docs/assets/earthrise.png"><img alt="Earthrise before and after G'MIC removed the noise we added" src="docs/assets/earthrise.png" width="100%"></a></p>

<sub>[Earthrise](https://commons.wikimedia.org/wiki/File:NASA-Apollo8-Dec24-Earthrise.jpg) · Bill Anders, Apollo 8, 24 December 1968. We added the noise on the left. [G'MIC](https://gmic.eu) removed it on the right.</sub>

[virtax](https://virtax.dev) can start a copy of a running machine on another server, memory and all. Tributary's OpenMP library [splits a loop across those machines](#how-it-works). Each copy sends back the memory pages it wrote. The original merges the changes and returns from the call.

Preload [one library](guest/tributary.c) and run [one service on each host](host/service.mjs). The program and virtax stay unchanged. The film follows G'MIC cleaning up noise we added to Earthrise.

| G'MIC 4.1.2 in [the film](https://youtu.be/2mqexunWZFA) | What happened | Start to finish |
|---|---|---:|
| Fastest server alone | Best of 12 runs, two per server | 116.4 s |
| Six servers | No reboot | **33.8 s** |
| Six, helper rebooted at 12.2 s | Server 3 took over the missing batch at 17.1 s | **38.2 s** |
| Six, original's server rebooted at 16.2 s | Server 4 picked up the program at 42.2 s and repeated the loop | **82.5 s** |

**Why 87 the first time and zero the second?** In the first run the original remembered which 24 iterations it had given the missing copy. In the second we had set `TRIBUTARY_HEIR=1`. Server 4 restored the machine from a snapshot taken at the start of the loop. G'MIC had already read the photograph, but no copy had received any work yet.

```text
# Helper rebooted. The replacement gets the same 24 iterations.
piece copy 1 loop 0 from 87 count 24 of 384
again copy 1 loop 0 from 87 count 24 of 384

# Original's server rebooted. The first batch of the new loop.
piece copy 3 loop 0 from 0 count 32 of 384
```

[All eight filmed runs](results/2026-12-25-six-servers-filmed) produced the same file. Here's the checksum from server 4.

```console
$ sha256sum clean.png
b0ea878856ee05d3f3e825e2aaf69b71d5ec8c7ce1159e8faa0a7460e188cfad  clean.png
```

<sub>25 December 2026 · [Tributary at the time of filming](https://github.com/fexx301/tributary/commit/0d236bf9f0d3b0fa02fbe791e0a5bdd6942af0d7) · virtax 0.1.21 · six Google Cloud `n2-standard-4` workers and a separate server for the pool. Server 2 set the solo time. The reference file in the film came from server 1. The library has changed since: [the same takes with that of 26 December](docs/tests.md#nineteenth-test-the-library-as-it-is-handed-in).</sub>

## The merge

The original hands out work but leaves the loop's data alone. It can compare each returned page with the values every copy started from. Here two copies changed different words on the same page.

```text
the original has   1 1 1 1
copy 0 sent        5 1 1 1     it wrote the first number
copy 1 sent        1 1 1 7     it wrote the last
merged             5 1 1 7
```

**If Tributary detects that two copies changed the same word, it discards the entire merge and runs the loop locally.** By default it checks eight bytes at a time before applying any changes. Here [every iteration writes one byte](test/clash.c), so eight of them share a word. It needs no virtax: `TRIBUTARY_SERVICE=fork` makes copies of the process instead.

```console
$ TRIBUTARY=2 TRIBUTARY_SERVICE=fork TRIBUTARY_STATS=1 LD_PRELOAD=./tributary.so LD_BIND_NOW=1 ./clash
tributary: region 0: ran here: copies 1 and 0 both changed the word at 0xfffffd136828; ...
100 (want 100)
```

A conflict check can miss a dependency. Two iterations can each look at what the other is about to change, and then write to different words. Databases call that write skew, and no comparison finds it. So a loop that goes by what others do is refused before anything is compared. We wrote [78 programs to look for mistakes](#we-attacked-it) and list the [cases we still miss](#where-it-helps-and-where-it-does-not). Four checks catch what the comparison cannot.

- **A rehearsal.** Each copy first runs the region on one thread, with no iterations. If that writes anything, the region does more than its loop, and stays at home.
- **A filter.** Each copy works under seccomp. If it reads a file or sends a packet, its answer is thrown away.
- **Refusals by name.** Barriers, locks, flushes, tasks, nested regions, `rand` and more end the attempt as they are met.
- **A breakpoint on every atomic.** A program can make a lock of its own out of one. So in a copy, [a breakpoint takes the place of each atomic and each fence](guest/atomics.h) in the program's code, and a loop that comes to one stays at home.

In [guest/merge.h](guest/merge.h), `agree` checks the returned pages before `apply` writes any of them.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/parts-dark.svg">
  <img alt="Three servers over a pool of shared storage: the program and copy 0 on server 1, copies 1 and 2 on the others, a host service on each. The numbers are those of the steps below." src="docs/assets/parts-light.svg" width="100%">
</picture>

1. At a parallel loop, the program calls Clang's OpenMP runtime through `__kmpc_fork_call`. [tributary.so](guest/tributary.c), preloaded, takes the call and asks the host service for copies.
2. The [host service](host/service.mjs) learns from virtax which machine is asking, saves a snapshot (a *point* in virtax), and starts one machine from that point on each server. No machine holds a key, and none can fork another.
3. Each copy wakes inside the same call, and runs its share with the program's own OpenMP on all its processors. The original deals the work out in pieces, so a copy that is faster, or woke sooner, does more.
4. Each copy sends the pages it wrote straight to the original, whose address it still has in memory.
5. The original merges them, folds the reductions, and returns from the call.

The timeline shows [one recorded run of XSBench](docs/tests.md#ninth-test-the-same-after-the-fixes) to scale.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/timeline-dark.svg">
  <img alt="Timeline of one run of XSBench: 21.7 seconds on three servers with Tributary, 56.1 on the fastest of them without" src="docs/assets/timeline-light.svg" width="100%">
</picture>

### What each part of virtax does here

| Without | What breaks |
|---|---|
| Points with memory | The heap, the stack and libomp's threads would have to be shipped to each copy and rebuilt |
| Copy-on-write memory | A copy beside the original would cost all of its memory again |
| Placement, and points kept in the pool | No copy on another server, and no second try when a server dies |
| A network of the machines' own | A copy could not answer the original directly |
| Host services and `WhoIs` | Each machine would need an API key to fork itself |
| Points that outlive their server | The program would be gone with its own server. But in the point it waits for its copies, so a machine made from it elsewhere goes on in its place, inside the same call ([if you ask for it](#when-the-programs-own-server-dies)) |
| A service on every server, and the control API | Nobody would be left to make that machine, or to tell a dead server from a program that has ended |

## We attacked it

The first version passed every test we had. Then we wrote 24 small programs to get a wrong answer out of it, and **39 of 48 runs came out wrong or crashed**. Four of them:

| The program | Right | It said |
|---|---|---|
| [Allocates in one loop, fills it in the next](test/holes/01-second-region-writes-memory-a-region-allocated.c) | 1998000 | 0 |
| [Calls a function that has a loop of its own](test/holes/02-nested-region-shared-out-twice.c) | 10000 | 5000 |
| [Has each thread count itself in a reduction](test/holes/08-work-of-each-thread-in-a-reduction.c) | 1004 | 1009 |
| [Reads a shared file inside the loop](test/holes/04-reads-a-shared-file.c) | 499500 | 124750 or 125250 |

The 7,554 runs at the top of this page come from three sets of programs. The first set now has [78 programs](test/holes). [Each runs twice](test/holes.sh), with two and three copies of the process. **All 156 runs match the program's own answer**, including the loops Tributary refuses to merge.

One failure we found on 25 December was easy to miss. When the kernel tried to write to a page we were watching, the system call failed without triggering our page fault handler. [Program 59](test/holes/59-kernel-may-not-write.c) caught it.

On 26 December we went for the blind spots that this page had listed itself. Nine of ten correct programs got a wrong answer without a word, or crashed after a merge. In one, two neighbours each took a [lock made of OpenMP's own atomics](test/holes/62-lock-made-of-atomics.c), each saw the other's place free, and both moved in. With that repaired, a second reading still got 14 of its 27 programs wrong. A lock [on the stack](test/holes/68-locks-of-every-kind.c) went unseen, and so did a [fence](test/holes/69-fences.c). That is why every atomic has a breakpoint now.

[Programs made by chance](test/chance.sh) then found what no reading had: a loop that [collects in a vector](test/holes/77-collected-in-a-vector.cpp) came back with its first elements overwritten. The library of that morning gets 160 of their first 600 runs wrong. **Now 2,000 programs in C and C++ are right in all of their 6,000 runs**, on two, three and five copies. The [programs that LLVM and the OpenMP validation suite use](test/suites.sh) to test an OpenMP do on copies what they do alone, in all 1,398 runs of 699. The [test record](docs/tests.md#never-a-wrong-answer-without-a-word) describes what we fixed and what remains.

## When a server dies

**A copy's server.** Each copy sends a heartbeat every 300 ms. After 3 seconds of silence, the original has it started again from the same point, on another server. The original replays the assignments it recorded for that copy. The other copies keep working. See [the replay starting at iteration 87](#six-servers). If the program itself is killed, its copies notice within 30 seconds and have themselves removed.

### When the program's own server dies

With `TRIBUTARY_HEIR=1`, Tributary can recover the program from its first shared region onward. The point lives in the shared pool. Inside it the original is already waiting for its copies.

If a copy loses contact with the original, the host service beside it checks whether the original's server died or restarted. Only then does it start a new machine from the point. The new original wakes inside the same OpenMP call and repeats the region with fresh copies. Between regions one copy stays on watch on another server.

In [a separate test](docs/tests.md#eleventh-test-the-server-dies-at-any-moment) we forced a reboot at eight randomly chosen moments. The program reached the right answer all eight times. That page also has what failed on the way there.

- **Recovery is off by default.** Run the program as the machine's own command. A takeover gives it a new machine ID, address and log.
- **Work can repeat.** The takeover in the film took 26 seconds. The new machine repeats the work since the saved point, one region or up to eight short ones. It may send the same network messages again.
- **There are gaps.** Nothing protects the program before its first shared region. About once in a hundred short regions the watch is away for a second while virtax merges memory layers.
- **A normal exit, stop or pause stays in effect.** Restarting the machine yourself looks like a server failure.
- **A network partition can leave the old program running.** The service stops the old machine when its server comes back.

## Benchmarks

We timed each server alone and compared against the fastest. The six-server runs used virtax 0.1.26, which the scripts install. These are separate experiments from the film. Each photograph test adds fresh noise, then uses that same input for every run in the comparison.

### Three servers with eight processors each

| Unchanged program | Fastest server alone | Two servers | Three servers | Speedup |
|---|---:|---:|---:|---:|
| G'MIC, cleaning the photograph | 60.7 s | 42.9 s | **31.3 s** | 1.9× |
| G'MIC with a [helper rebooted](results/2026-12-24-after-the-fixes/last/power-cut.txt) | 60.7 s | — | **43.9 s** | 1.4× |
| [RSBench](docs/others.md), a neutron transport benchmark | 84.5 s | 45.6 s | **30.4 s** | 2.8× |
| [miniBUDE](docs/others.md), docking a molecule to a protein | 147.4 s | 81.0 s | **54.1 s** | 2.7× |
| XSBench, another neutron transport benchmark | 56.1 s | 31.8 s | **21.7 s** | 2.6× |

The answers matched the solo runs. Times cover the whole program, including the fork and merge. [G'MIC and XSBench](docs/tests.md#ninth-test-the-same-after-the-fixes) ran on virtax 0.1.19, [RSBench and miniBUDE](docs/others.md#on-three-real-servers) on 0.1.20. We report the median of three for the photograph without a reboot, one run with a reboot and the better of two for the other programs.

### Six servers with four processors each

| Unchanged program | Fastest server alone | Six servers | Speedup |
|---|---:|---:|---:|
| RSBench | 82.4 s | 16.8 s | **4.9×** |
| XSBench | 55.9 s | 13.7 s | **4.1×** |
| miniBUDE | 139.9 s | 36.2 s | **3.9×** |
| G'MIC, cleaning the photograph | 112.2 s | 32.2 s | **3.5×** |
| G'MIC with a helper rebooted, at three moments | 112.2 s | 35.8 to 47.6 s | 2.4 to 3.1× |
| G'MIC with its own server rebooted, at three moments | 112.2 s | 66.9 to 80.0 s | 1.4 to 1.7× |

These [runs](results/2026-12-29-virtax-0.1.26/six-servers) of 29 December used smaller problems than the three-server tests, except for the photograph. [The first try that evening](docs/tests.md#twenty-first-test-six-servers-on-virtax-0126) gained nothing for RSBench and miniBUDE: one copy had no room beside the program, and Tributary gave up the whole fork. It now starts that copy on another server. [On virtax 0.1.21](docs/tests.md#nineteenth-test-the-library-as-it-is-handed-in) the first four rows were 5.0×, 4.0×, 3.9× and 3.5×. In [the first test of this kind](docs/tests.md#fourteenth-test-six-servers) XSBench reached 3.6×, and missed the 4× we had set before the runs.

## Programs that others wrote

We built Tributary with XSBench, smallpt and G'MIC. To see how it would do on other programs, we [listed twelve more](docs/others.md) before the runs that count. Five had been tried with small inputs the night before. All twelve built unchanged.

- **Correctness.** [On one machine, with processes standing in for copies](docs/others.md#what-came-out), we forced the library to try every loop, however short. It made **12,512 merges**. All twelve programs passed their answer checks.
- **Speed.** [On three real servers](docs/others.md#on-three-real-servers), we let Tributary choose which loops to share. Three ran faster. RSBench reached 2.8×, miniBUDE 2.7× and lavaMD 1.5×.

The other nine stayed on one server. For eight of them [the loops are too short](docs/others.md#why-nine-stay-at-home) to be worth a fork, and we measured how short. In the ninth, EP, threads wait for each other, which the library does not follow.

## For judges

We started building Tributary on 23 December 2026 for the [virtax holiday hackathon](https://virtax.dev/hackathon/). Both experiments start from a virtax snapshot. The [memory merge (0:46)](https://youtu.be/2mqexunWZFA?t=46) returns to a running program. The [disk merge (2:26)](https://youtu.be/2mqexunWZFA?t=146) starts a new guest from the combined files. The [native root experiment](#a-native-linux-root) came after the film. Run `python3 -B disk/native.py` to check it on a laptop.

| Criterion | Memory · OpenMP | Disk · tracked files |
| --- | --- | --- |
| **What it does with virtax** | The [host service](host/service.mjs) uses [virtax points and placement](#what-each-part-of-virtax-does-here) to start copies and [recover from a reboot](#when-a-server-dies). | Compare the [stock guest](disk/capture/m11/live.mjs.md) and [custom EFI launch](disk/capture/m12/live.mjs.md). Both read frozen disks on another worker after the publisher stops. |
| **How hard the problem is** | [Two copies can change one page](#the-merge). The [library](guest/merge.h) checks words before writing them back. [Atomic instructions](guest/atomics.h) can reveal hidden dependencies. | A program can act on a file being absent. The [file merger](disk/v2/merger.py) checks names. The [native driver](disk/kernel/m11/fs/tributary_stable.c) records logical reads even on a cache hit. |
| **How well it is built** | [330 process checks](#check-it-yourself), 69 host tests for [the service](host/service.test.mjs) and [takeover](host/heir.test.mjs), and [the failures that changed the design](docs/tests.md). | [Check the filmed run](disk/machine/m10/verify.py), [replay the native roots](disk/kernel/m12/verify.py) and [recompute the benchmark](disk/kernel/m12/tools/bench.py). |

### Four reports to virtax

The virtax team confirmed [all four reports](docs/virtax-notes.md) and has fixed them.

- [#2008](https://github.com/boxd-sh/virtax/issues/2008) · Capturing a newly started machine could fail with `disk-not-whole`. Fixed in 0.1.21.
- [#2141](https://github.com/boxd-sh/virtax/issues/2141) · A command launched with `exec` could die in a copy. We [tested a workaround](docs/tests.md#fifteenth-test-virtax-0121-and-the-host-service-in-steps). Fixed in 0.1.22.
- [#2357](https://github.com/boxd-sh/virtax/issues/2357) · The guest saw CPU sockets with no cores. We built and tested a 15-line fix that let both Clang's and Intel's OpenMP runtimes start. Fixed in 0.1.23.
- [#2358](https://github.com/boxd-sh/virtax/issues/2358) · Bundling the TypeScript SDK left out the protocol definitions it reads at runtime. Fixed in 0.1.23.

## Where it helps, and where it does not

**Tributary Disk** covers tracked application files with a fixed runtime. The native driver uses fixed directories and 1,023 slots of up to 60 KiB per file. The [disk walkthrough](disk/README.md#where-the-guarantee-ends) explains what happens when a program reads outside the mount. Arbitrary operating-system changes, live memory and external effects are outside this experiment.

**The OpenMP library needs**

- **Clang's OpenMP.** GCC's makes other calls, which Tributary does not take.
- **Loops of some 5 seconds or more** on one server, that work more than they write. One of 6.0 s took 4.1 s on two servers, and no less on three. One that filled a gigabyte in 46.2 s took 35.3 s on two.
- **A fast pool,** since each copy elsewhere brings the machine's memory over from it. On one cloud disk of 165 MB/s, a loop of 5.3 s took 12.2 s on three servers.
- **Room for a second machine** on the program's own server, and for what the program had in memory at the fork. Since 0.1.25 a virtax worker gives out no more memory than it has. A copy that does not fit there goes to another server, which then does two shares. `overcommit = 2.0` for that `[[worker]]` in `cluster.toml` brings the old limit back.
- **A program that is right with any number of threads,** as OpenMP programs should be. One that counts on having four gets the answer of eight, or of more.

**It leaves alone** short loops, regions whose threads wait for each other or look at what others do, loops with atomics, and any program with timers or threads of its own. Before a loop's first fork, a child of the process tries a few iterations: if it is too short, or would be refused, it stays at home until it has grown long enough.

**Its limits:** one such program to a machine, since whatever else runs there is copied and then stopped; 500 forks of a machine in all, as virtax can keep 64 MiB of its pool for each; and the copies of four regions at one time. A loop is given up, and starts over at home, if its copies get no further for 15 minutes (`TRIBUTARY_LIMIT`, in seconds). Of a loop with a static schedule and a reduction Tributary only knows how long it should take, and not even that if one iteration takes half a second.

**It does not see** that a program counts how many of its threads had something to do: two copies of four threads are eight. Nor does it see an atomic on 16 bytes that the compiler made a plain instruction. The [head of the library](guest/tributary.c) lists the rest.

## Use it on a cluster of yours

These steps install the OpenMP library and host service. The [disk replay](disk/README.md#try-it-on-a-laptop) runs separately.

1. Build the library where your program is built, and put it in the machine's image: `clang -O2 -fPIC -shared -static-libgcc -o tributary.so guest/tributary.c -ldl -lpthread`
2. Add the host service to `cluster.toml` and run `virtax-install up`. Its image is `host/service.mjs`, `node_modules` and a `node` program; [lib.sh](lib.sh) builds it.

   ```toml
   [[cluster.host_services]]
   name = "tributary"
   at = "10.64.255.200"
   image = "registry.example.com/tributary:1"
   command = ["/node", "/var/lib/virtax/services/host/tributary/files/service.mjs"]
   variables = { VIRTAX_API = "10.0.0.10", VIRTAX_API_KEY = { store = "sto_...", name = "key" } }
   ```
3. Start your program inside the machine. For example, with four processors per worker and six workers, run G'MIC on x86-64 like this.

   ```sh
   TRIBUTARY=6 TRIBUTARY_STATS=1 LD_PRELOAD=/tributary.so LD_BIND_NOW=1 \
     OMP_NUM_THREADS=4 KMP_AFFINITY=disabled \
     gmic earthrise.ppm denoise 10,45,7,15,1,0 round o clean.png
   sha256sum clean.png
   ```

   Set `TRIBUTARY` to the number of copies and `OMP_NUM_THREADS` to the processors per machine. With `TRIBUTARY_STATS=1` the library reports which regions it merged and why others ran locally. Before virtax 0.1.23, libomp 21 needs `KMP_AFFINITY=disabled` on an x86-64 machine even without Tributary.

   For the [original's recovery run](#when-the-programs-own-server-dies), also set `TRIBUTARY_HEIR=1` and launch G'MIC as the machine's own command.

## Check it yourself

| | Needs | What it shows |
|---|---|---|
| `python3 -B disk/replay.py` | Python 3.12+ on macOS or Linux | Reconstructs six disks, checks the recorded virtax boots and verifies the two different ways a merge can fail |
| `python3 -B disk/native.py --full` | Python 3.12+ on macOS or Linux | Checks both native runs, 900 timing samples and two executions of the same 1,000-pair regression plan |
| `disk/kernel/build.sh DIR` and then `sudo python3 -B disk/kernel/live.py DIR` | Linux with KVM and [a few packages](disk/kernel/README.md#run-it-live) | Builds Linux with the native driver from source, merges what 100 new pairs of branches did on it, and boots from a merged volume |
| `test/merge.sh`, `test/holes.sh`, `test/lost.sh` | Linux, `clang`, `libomp-dev`, and two minutes | The merge, the 78 programs, and copies that die, with processes in place of machines. No virtax |
| `test/chance.sh` | The same, and `python3` | Another 200 programs, made by chance in C and C++. `test/chance.sh 200 201` makes the next 200 |
| `test/suites.sh` | The same, and `git` | The programs that LLVM and the OpenMP validation suite use to test an OpenMP, alone and on copies |
| `test/instructions.sh` | The same, on x86-64 | Where the library reads an instruction, `objdump` reads one too: a breakpoint must not land in the middle |
| `./programs.sh` | An empty Ubuntu server with KVM and kernel 6.17 or later, `sudo apt install docker.io jq gcc clang libomp-dev libpng-dev nodejs npm`, and its user in the group `docker`. It installs virtax, which has no uninstall | XSBench, [smallpt](https://www.kevinbeason.com/smallpt/) and G'MIC, unchanged, on copies of a real machine: the same checksum, and the same pictures byte for byte |
| `./test.sh` | The same | 20 forks from inside a function call |
| `./speed.sh`, `./others-speed.sh`, `./crash.sh` | Two workers. [cloud/gcp.sh](cloud/gcp.sh) and [mac/](mac) make them | Scaling and recovery after a forced reboot |

To run the checks on GitHub, fork this repository, enable Actions and run [**prove**](.github/workflows/prove.yml). One job runs three programs on a single virtax host. A second runs the process checks and twelve third-party programs. The [disk workflow](.github/workflows/disk.yml) checks all three recordings, verifies the native regression matrices, generates 1,000 pairs of edits for the file-tree merger, and runs 200 new pairs on the native driver in a kernel that it builds from source. The speed measurements need separate servers.

[OpenMP test log](docs/tests.md) · [Benchmark records](results/) · [Disk evidence](disk/evidence/)

GitHub Actions · [Memory checks](https://github.com/fexx301/tributary/actions/workflows/merge.yml) · [virtax runs](https://github.com/fexx301/tributary/actions/workflows/test.yml) · [Disk checks](https://github.com/fexx301/tributary/actions/workflows/disk.yml)

## What came before

[SnowFlock](https://sysweb.cs.toronto.edu/publications/86) (EuroSys 2009) forked virtual machines across a cluster, and threw the clones' memory away. [Determinator](https://pdos.csail.mit.edu/6.828/2010/readings/determinator.pdf) (OSDI 2010) gave each thread a workspace of its own and merged them. Tributary puts the two together, for unchanged OpenMP programs on virtax.

## Licence

[MIT](LICENSE) except for the [Mac test module](mac/cmo) and the [native Linux filesystem drivers and probe](disk/kernel/), which are [GPL-2.0-only](disk/kernel/GPL-2.0-only.txt). The recorded disk images include [Lua](disk/machine/m10/LUA-LICENSE.txt) and [musl](disk/machine/m10/MUSL-COPYRIGHT.txt).
