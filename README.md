<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="Tributary" src="docs/assets/logo-light.svg" width="380">
  </picture>
</h1>

<p align="center"><strong>virtax forks machines. Tributary puts the copies back together.</strong></p>

<p align="center">
  <a href="https://youtu.be/B7jnTHTHd_Q"><b>Watch the OpenMP film (3 min)</b></a> ·
  <a href="#six-servers">Six servers</a> ·
  <a href="#the-merge">The merge</a> ·
  <a href="#boot-the-merge">Boot the merge</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#when-a-server-dies">When a server dies</a> ·
  <a href="#for-judges">For judges</a> ·
  <a href="#use-it-on-a-cluster-of-yours">Use it</a>
</p>

<p align="center">
  <a href="https://github.com/fexx301/tributary/actions/workflows/merge.yml"><img alt="Merge, holes and crashes" src="https://github.com/fexx301/tributary/actions/workflows/merge.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/fexx301/tributary/actions/workflows/test.yml"><img alt="On real virtax machines" src="https://github.com/fexx301/tributary/actions/workflows/test.yml/badge.svg?branch=main"></a>
</p>

[Merge memory](#six-servers) to run an unchanged OpenMP program across six servers. [Merge files](#boot-the-merge) from two machines and boot a third from the combined result.

**G'MIC started on server 1 and finished on server 4.** We forced server 1 to reboot while G'MIC was cleaning Earthrise. With [recovery enabled](#when-the-programs-own-server-dies), the unchanged program took **82.5 seconds** on six servers, including the restart. It beat the fastest server working alone by **33.9 seconds** and produced the same file, byte for byte.

<p align="center"><a href="#six-servers"><img alt="Earthrise before and after G'MIC removed the noise we added" src="docs/assets/earthrise.png" width="100%"></a></p>

<sub>[Earthrise](https://commons.wikimedia.org/wiki/File:NASA-Apollo8-Dec24-Earthrise.jpg) · Bill Anders, Apollo 8, 24 December 1968. We added the noise on the left. [G'MIC](https://gmic.eu) removed it on the right.</sub>

[virtax](https://virtax.dev) can start a copy of a running machine on another server, memory and all. At a parallel loop in a program built with Clang's OpenMP, each copy does a share of the work. Tributary merges the changes into the original's memory and returns from the call.

Preload [one library](guest/tributary.c) and run [one service on each host](host/service.mjs). Both the program and virtax stay unchanged.

**We tried hard to make it wrong.** [77 programs written for that, 2,000 made by chance, and 699 that others wrote to test an OpenMP](#we-attacked-it): none of their 7,552 runs is wrong. The library we had on the morning of 26 December gets 160 of the first 600 random ones wrong.

**Try the disk merge on a laptop.** Run `python3 -B disk/replay.py` or [watch the terminal recording](disk/README.md#try-it-on-a-laptop).

## Six servers

| G'MIC 4.1.2 in [the film](https://youtu.be/B7jnTHTHd_Q) | What happened | Start to finish |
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

<sub>25 December 2026 · [Tributary at the time of filming](https://github.com/fexx301/tributary/commit/0d236bf9f0d3b0fa02fbe791e0a5bdd6942af0d7) · virtax 0.1.21 · six Google Cloud `n2-standard-4` workers and a separate server for the pool. Server 2 set the solo time. The reference file in the film came from server 1. The library has changed since: [the same takes with it as it is now](docs/tests.md#nineteenth-test-the-library-as-it-is-handed-in).</sub>

We wrote all of Tributary during the [virtax holiday hackathon](https://virtax.dev/hackathon/), starting on 23 December 2026. [Find the code and tests for each judging criterion](#for-judges).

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

A conflict check can miss a dependency. Two iterations can each look at what the other is about to change, and then write to different words. Databases call that write skew, and no comparison finds it. So a loop that goes by what others do is refused before anything is compared. We wrote [77 programs to look for mistakes](#we-attacked-it) and list the [cases we still miss](#where-it-helps-and-where-it-does-not). Four checks catch what the comparison cannot.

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

The suite now has [77 programs](test/holes). [Each runs twice](test/holes.sh), with two and three copies of the process. **All 154 runs match the program's own answer**, including the loops Tributary refuses to merge.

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

## Boot the merge

After the film we tried merging files. One copy changed the formula. The other changed the multiplier. We made a disk for each version and asked virtax to boot each one on another server. The same startup command ran every time.

[![The original prints 12. Editing the formula produces 13, editing the multiplier produces 24, and booting the merged disk produces 25.](disk/boot.svg)](disk/evidence/arithmetic_merged.log)

This is a separate experiment called **Tributary Disk**. A mounted filesystem tracks what each copy reads and writes under `/srv/app` and `/etc/tributary`. The [merger](disk/v2/merger.py) checks those dependencies. The [image builder](disk/machine/m10/assemble.py) puts the combined files and a fixed runtime on a new ext4 disk.

We stopped the server that published the disks. The storage pool stayed up. On the other server, six fresh guests each ran `/box selftest` as PID 1 with one application disk. The fifth boot used filenames chosen after the fork and printed 68. The sixth boot exposed a bad combination of otherwise valid edits. We kept the previous good image active.

[Check all six boots and the conflict that produced no disk](disk/README.md). Python 3.12 or newer can recompute the merges and check the recorded boots offline.

## Benchmarks

We timed each server alone and compared against the fastest. These are separate experiments from the film. Each photograph test adds fresh noise, then uses that same input for every run in the comparison.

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
| RSBench | 86.0 s | 17.1 s | **5.0×** |
| XSBench | 58.0 s | 14.5 s | **4.0×** |
| miniBUDE | 144.2 s | 37.2 s | **3.9×** |
| G'MIC, cleaning the photograph | 117.4 s | 33.4 s | **3.5×** |
| G'MIC with a helper rebooted, at three moments | 117.4 s | 37.5 to 49.2 s | 2.4 to 3.1× |
| G'MIC with its own server rebooted, at three moments | 117.4 s | 77.5 to 83.1 s | 1.4 to 1.5× |

These [runs](results/2026-12-26-as-handed-in/six-servers), on virtax 0.1.21 and with [the library as it is now](docs/tests.md#nineteenth-test-the-library-as-it-is-handed-in), used smaller problems than the three-server tests, except for the photograph. In [the first test of this kind](docs/tests.md#fourteenth-test-six-servers) XSBench reached 3.6×, and missed the 4× we had set before the runs.

## Programs that others wrote

We built Tributary with XSBench, smallpt and G'MIC. To see how it would do on other programs, we [listed twelve more](docs/others.md) before the runs that count. Five had been tried with small inputs the night before. All twelve built unchanged.

- **Correctness.** [On one machine, with processes standing in for copies](docs/others.md#what-came-out), we forced the library to try every loop, however short. It made **12,512 merges**. All twelve programs passed their answer checks.
- **Speed.** [On three real servers](docs/others.md#on-three-real-servers), we let Tributary choose which loops to share. Three ran faster. RSBench reached 2.8×, miniBUDE 2.7× and lavaMD 1.5×.

The other nine stayed on one server. For eight of them [the loops are too short](docs/others.md#why-nine-stay-at-home) to be worth a fork, and we measured how short. In the ninth, EP, threads wait for each other, which the library does not follow.

## For judges

For a quick check on a laptop, run `python3 -B disk/replay.py`. The [disk walkthrough](disk/README.md) connects each result to the guest logs, the controller and the merge code. The film covers the OpenMP work.

| | Where to look |
|---|---|
| **What it does with virtax** | [What each part of virtax does here](#what-each-part-of-virtax-does-here), then the [host service](host/service.mjs): `fork` makes the copies, and `inherit` takes over when the program's own server dies |
| **How hard the problem is** | [guest/merge.h](guest/merge.h), then `__kmpc_fork_call` at the end of [guest/tributary.c](guest/tributary.c), which is a loop from start to end. [guest/atomics.h](guest/atomics.h) finds every atomic in the program's machine code, so that a copy stops before a lock that nobody told it of. The head of [guest/tributary.c](guest/tributary.c) says how to read the rest |
| **How well it is built** | [326 checks without virtax](#check-it-yourself), 67 host tests covering [the service](host/service.test.mjs) and [takeover](host/heir.test.mjs), and [the test log](docs/tests.md) with the rules and the runs that failed |
| **virtax itself** | [What we ran into](docs/virtax-notes.md). The virtax team confirmed all four of our reports. Version 0.1.21 fixed [#2008](https://github.com/boxd-sh/virtax/issues/2008). We [tested a workaround](docs/tests.md#fifteenth-test-virtax-0121-and-the-host-service-in-steps) for [#2141](https://github.com/boxd-sh/virtax/issues/2141). Repairs for [#2357](https://github.com/boxd-sh/virtax/issues/2357), of which we had built and tried one, and for [#2358](https://github.com/boxd-sh/virtax/issues/2358) are announced for the release after 0.1.22 |

## Where it helps, and where it does not

**It needs**

- **Clang's OpenMP.** GCC's makes other calls, which Tributary does not take.
- **Loops of some 5 seconds or more** on one server, that work more than they write. One of 6.0 s took 4.1 s on two servers, and no less on three. One that filled a gigabyte in 46.2 s took 35.3 s on two.
- **A fast pool,** since each copy elsewhere brings the machine's memory over from it. On one cloud disk of 165 MB/s, a loop of 5.3 s took 12.2 s on three servers.
- **A program that is right with any number of threads,** as OpenMP programs should be. One that counts on having four gets the answer of eight, or of more.

**It leaves alone** short loops, regions whose threads wait for each other or look at what others do, loops with atomics, and any program with timers or threads of its own. Before a loop's first fork, a child of the process tries a few iterations: if it is too short, or would be refused, it stays at home until it has grown long enough.

**Its limits:** one such program to a machine, since whatever else runs there is copied and then stopped; 500 forks of a machine in all, as virtax can keep 64 MiB of its pool for each; and the copies of four regions at one time.

**It does not see** that a program counts how many of its threads had something to do: two copies of four threads are eight. Nor does it see an atomic on 16 bytes that the compiler made a plain instruction. The [head of the library](guest/tributary.c) lists the rest.

## Use it on a cluster of yours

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

   Set `TRIBUTARY` to the number of copies and `OMP_NUM_THREADS` to the processors per machine. With `TRIBUTARY_STATS=1` the library reports which regions it merged and why others ran locally. On x86-64, libomp 21 needs `KMP_AFFINITY=disabled` on a virtax machine even without Tributary.

   For the [original's recovery run](#when-the-programs-own-server-dies), also set `TRIBUTARY_HEIR=1` and launch G'MIC as the machine's own command.

## Check it yourself

| | Needs | What it shows |
|---|---|---|
| `python3 -B disk/replay.py` | Python 3.12+ on macOS or Linux | Reconstructs six disks, checks the recorded virtax boots and verifies the two different ways a merge can fail |
| `test/merge.sh`, `test/holes.sh`, `test/lost.sh` | Linux, `clang`, `libomp-dev`, and two minutes | The merge, the 77 programs, and copies that die, with processes in place of machines. No virtax |
| `test/chance.sh` | The same, and `python3` | Another 200 programs, made by chance in C and C++. `test/chance.sh 200 201` makes the next 200 |
| `test/suites.sh` | The same, and `git` | The programs that LLVM and the OpenMP validation suite use to test an OpenMP, alone and on copies |
| `test/instructions.sh` | The same, on x86-64 | Where the library reads an instruction, `objdump` reads one too: a breakpoint must not land in the middle |
| `./programs.sh` | An empty Ubuntu server with KVM and kernel 6.17 or later, `sudo apt install docker.io jq gcc clang libomp-dev libpng-dev nodejs npm`, and its user in the group `docker`. It installs virtax, which has no uninstall | XSBench, [smallpt](https://www.kevinbeason.com/smallpt/) and G'MIC, unchanged, on copies of a real machine: the same checksum, and the same pictures byte for byte |
| `./test.sh` | The same | 20 forks from inside a function call |
| `./speed.sh`, `./others-speed.sh`, `./crash.sh` | Two workers. [cloud/gcp.sh](cloud/gcp.sh) and [mac/](mac) make them | Scaling and recovery after a forced reboot |

Without a server: fork this repository, allow workflows under *Actions*, and run **prove**. [One job](.github/workflows/prove.yml) runs three programs on a single virtax host. [Another](.github/workflows/prove.yml) uses process copies for the merge checks, the 77 adversarial programs, 100 new ones made by chance for that run and the twelve third-party programs. The [disk job](.github/workflows/disk.yml) replays the six boots and generates 1,000 pairs of edits. The speed measurements need separate servers.

[docs/tests.md](docs/tests.md) has every test's rule, result and failure, and [results/](results) has the records.

## What came before

[SnowFlock](https://sysweb.cs.toronto.edu/publications/86) (EuroSys 2009) forked virtual machines across a cluster, and threw the clones' memory away. [Determinator](https://pdos.csail.mit.edu/6.828/2010/readings/determinator.pdf) (OSDI 2010) gave each thread a workspace of its own and merged them. Tributary puts the two together, for unchanged OpenMP programs on virtax.

## Licence

[MIT](LICENSE), but for the kernel module in [mac/cmo](mac/cmo), which is GPL-2.0-only. It is only for running the tests on a Mac. The recorded disk images include [Lua](disk/machine/m10/LUA-LICENSE.txt) and [musl](disk/machine/m10/MUSL-COPYRIGHT.txt).
