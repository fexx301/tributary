<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="Tributary" src="docs/assets/logo-light.svg" width="380">
  </picture>
</h1>

<p align="center"><strong>Fork a running program across every server. Get one program back.</strong></p>

<p align="center">
  <a href="#the-merge">The merge</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#we-attacked-it">We attacked it</a> ·
  <a href="#when-a-server-dies">When a server dies</a> ·
  <a href="#for-judges">For judges</a> ·
  <a href="#use-it-on-a-cluster-of-yours">Use it</a>
</p>

<p align="center">
  <a href="https://github.com/fexx301/tributary/actions/workflows/merge.yml"><img alt="Merge, holes and crashes" src="https://github.com/fexx301/tributary/actions/workflows/merge.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/fexx301/tributary/actions/workflows/test.yml"><img alt="On real virtax machines" src="https://github.com/fexx301/tributary/actions/workflows/test.yml/badge.svg?branch=main"></a>
</p>

**Three servers clean this photograph together. The program was written for one server, and nobody changed it. Halfway through, we cut the power of one of the three. The file still comes out the same, byte for byte, and sooner than from one healthy server.**

<p align="center"><img alt="The Earth over the edge of the Moon's shadow, on the left full of noise, on the right clean" src="docs/assets/earthrise.png" width="100%"></p>

```console
# one server: 62.8 s
$ gmic earthrise.ppm denoise 10,45,7,15,1,0 round o clean.png && sha256sum clean.png
240205157debb035...  clean.png

# three servers, and in the middle one of them loses its power: 43.9 s
$ TRIBUTARY=3 TRIBUTARY_STATS=1 LD_PRELOAD=/tributary.so LD_BIND_NOW=1 \
  gmic earthrise.ppm denoise 10,45,7,15,1,0 round o clean.png && sha256sum clean.png
...
tributary: copy 1 is lost, 15793 ms after the call; started again
tributary: region 0: merged; ... 82605616 bytes sent, 20170 pages
...
240205157debb035...  clean.png
```

<sub>From one [recorded run](results/2026-12-24-after-the-fixes/last/power-cut.txt), shortened; some settings are left out ([how to use it](#use-it-on-a-cluster-of-yours)). The photograph is part of [Earthrise](https://commons.wikimedia.org/wiki/File:NASA-Apollo8-Dec24-Earthrise.jpg) (Bill Anders, Apollo 8, 1968); we added the noise. [G'MIC](https://gmic.eu) is the image processor behind plug-ins for GIMP and Krita.</sub>

A program that needs more processors than its server has must be rewritten to pass messages, or wait while the servers beside it sit idle. [virtax](https://virtax.dev) can start a copy of a running machine on another server, memory and all, but then you have several programs. **Tributary makes them one again.** At a parallel loop it copies the machine to every server, gives each copy a share of the work, and merges what they wrote back into the original's memory. The program carries on, and never learns that it was somewhere else.

- **It is right, or it stays at home.** What the library cannot vouch for runs where it was. We wrote [61 programs to get a wrong answer out of it](#we-attacked-it), and say [what it still does not see](#where-it-helps-and-where-it-does-not).
- **It survives losing a server,** and if you ask for it, [the program's own](#when-the-programs-own-server-dies).
- **virtax is unchanged.** Tributary is a [host service](host/service.mjs) of 590 lines and a [library](guest/tributary.c) to preload.

| Unchanged program | Fastest server alone | Two servers | Three servers | |
|---|---|---|---|---|
| G'MIC, cleaning the photograph | 60.7 s | 42.9 s | **31.3 s** | 1.9 × |
| The same, with **one server's power cut** | 60.7 s | | **43.9 s** | 1.4 × |
| [RSBench](docs/others.md), a neutron transport benchmark | 84.5 s | 45.6 s | **30.4 s** | 2.8 × |
| [miniBUDE](docs/others.md), docking a molecule to a protein | 147.4 s | 81.0 s | **54.1 s** | 2.7 × |
| XSBench, another neutron transport benchmark | 56.1 s | 31.8 s | **21.7 s** | 2.6 × |

Every answer was the same as on one server, and the times include everything, from starting the copies to the merge.

**On six smaller servers,** RSBench ran 5.0 times as fast as on the fastest of them alone, miniBUDE 3.8, XSBench 3.6 and the photograph 3.5. XSBench missed [the 4 that we had set beforehand](docs/tests.md#fourteenth-test-six-servers).

**Not every program gains.** Of [twelve that others wrote](#programs-that-others-wrote), all gave the right answer, three ran faster, and nine stayed on one server.

<sub>Three `n2-standard-8` servers of Google Cloud with 8 processors, virtax's machines nested inside them, the pool on two NVMe disks of a fourth; the six had 4 processors each. RSBench and miniBUDE ran on virtax 0.1.20, the rest on 0.1.19. The photograph: medians of three; the others: the better of two. [The rules were committed before the runs](docs/tests.md#ninth-test-the-same-after-the-fixes), and the runs that missed them are there too.</sub>

Built for the [virtax holiday hackathon](https://virtax.dev/hackathon/). All of it was written from 23 December 2026 on; there is no earlier code.

## The merge

This is the hard part. While the copies work, the original does nothing but wait. So its memory is still exactly what every copy started from, and wherever a page that comes back differs, that copy wrote it:

```text
the original has   1 1 1 1
copy 0 sent        5 1 1 1     it wrote the first number
copy 1 sent        1 1 1 7     it wrote the last
merged             5 1 1 7
```

If two copies changed the same 8 bytes, nobody can say which of them is right. Then nothing at all is applied, and the original runs the loop itself. This is a real machine doing so, for [a loop](test/clash.c) in which every iteration adds to one number:

```console
$ TRIBUTARY=2 TRIBUTARY_STATS=1 LD_PRELOAD=/tributary.so LD_BIND_NOW=1 ./clash 1000
tributary: region 0: ran here: copies 1 and 0 both changed the word at 0x7ffdeeafa8c0; ...
1000 (want 1000)
```

That rule alone is [not enough](#we-attacked-it), and a merge that is wrong without a word would be worse than none. So a loop is merged only if the library can vouch for all of it:

- **A rehearsal.** Each copy first runs the region on one thread, with no iterations. If that writes anything, the region does more than its loop, and stays at home.
- **A filter.** Each copy works under seccomp. If it reads a file or sends a packet, its answer is thrown away.
- **Refusals by name.** Barriers, locks, tasks, nested regions, `rand` and more end the attempt as they are met.

The merge itself is [guest/merge.h](guest/merge.h), in 140 lines.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/parts-dark.svg">
  <img alt="Three servers over a pool of shared storage: the program and copy 0 on server 1, copies 1 and 2 on the others, a host service on each. The numbers are those of the steps below." src="docs/assets/parts-light.svg" width="100%">
</picture>

1. The program reaches a parallel loop and calls `__kmpc_fork_call`, as every program built with Clang's OpenMP does. [tributary.so](guest/tributary.c), preloaded, takes the call and asks the host service for copies.
2. The [host service](host/service.mjs) learns from virtax which machine is asking, takes a point of it, and starts one machine from that point on each server. No machine holds a key, and none can fork another.
3. Each copy wakes inside the same call, and runs its share with the program's own OpenMP on all its processors. The original deals the work out in pieces, so a copy that is faster, or woke sooner, does more.
4. Each copy sends the pages it wrote straight to the original, whose address it still has in memory.
5. The original merges them, folds the reductions, and returns from the call.

One recorded run, to scale:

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

We did it again five times, and found 36 more that were wrong, crashed, hung, or came close to it. The latest are from 25 December: when the kernel writes to memory that we watch, it raises no fault, it only fails, and we had missed that. All 60 are right now, or run at home, and they run at every change to the library. We do not claim that there is no other.

## When a server dies

**A copy's server.** Every copy reports every 300 ms that it lives. After 3 seconds of silence, the original has it started again from the same point, on another server. The original has not changed, so the new copy does the very same work. That is the run at the top of this page. If the program itself is killed, its copies notice within 30 seconds and have themselves removed.

### When the program's own server dies

With `TRIBUTARY_HEIR=1` the program survives that as well, from its first region on. The point is in the pool, and in it the program is waiting for its copies. So when a copy no longer reaches the original, and its server is dead or has begun anew, the host service beside that copy starts a machine from the point on its own server. It goes on as the original, inside the same call, with new copies, and does that region again. The old machine is stopped, and kept. Between regions, one copy stays on watch on another server.

In [our test](docs/tests.md#eleventh-test-the-server-dies-at-any-moment) the power was cut at eight random moments, and the program reached the right answer all eight times. That page also has what failed on the way there.

- **Off unless you ask,** because it replaces your machine with a new one, with a new id, address and log. Run the program as the machine's own command.
- **It costs time and room:** 15 to 25 s to be sure that the server is lost, then whatever was done since the point, one region or up to eight short ones. What the program sent over the network since then is sent again. One idle copy stays on another server.
- **There are gaps:** nothing protects the program before its first region, and about once in a hundred short ones the watch is away for a second, so that virtax can merge the layers of the program's memory.
- **A program that ended, or that you stopped or paused, stays so.** But if you restart its machine yourself, that looks like a power cut.
- **A server that was only cut off** still has the old program on it. The two never meet, and the old one is stopped once the server is back.

## Programs that others wrote

XSBench, smallpt and G'MIC are what we built this with, so they say little about the next program. So we chose [twelve more](docs/others.md), and wrote down the rule for them before the runs that count. (Five had been tried with small problems the night before.) All twelve build unchanged and give the right answer, even with every loop forced out to copies: 12,512 merges. Three ran faster: RSBench and miniBUDE as above, and lavaMD 1.5 times.

The other nine stayed on one server. For eight of them [the loops are too short](docs/others.md#why-nine-stay-at-home) to be worth a fork, and we measured how short. In the ninth, EP, threads wait for each other, which the library does not follow.

## For judges

| | Where to look |
|---|---|
| **What it does with virtax** | [What each part of virtax does here](#what-each-part-of-virtax-does-here), then the [host service](host/service.mjs): `fork` makes the copies, and `inherit` takes over when the program's own server dies |
| **How hard the problem is** | [guest/merge.h](guest/merge.h), then `__kmpc_fork_call` in [guest/tributary.c](guest/tributary.c), which is a loop from start to end. The head of that file says how to read the rest |
| **How well it is built** | 286 checks that need no virtax (`test/merge.sh`, `test/holes.sh`, `test/lost.sh`), 67 tests of the host service, and [docs/tests.md](docs/tests.md): each rule, the date it was set, and the runs that failed |
| **virtax itself** | [What we ran into](docs/virtax-notes.md). Both faults that we reported were confirmed: [one](https://github.com/boxd-sh/virtax/issues/2008) is repaired in 0.1.21, and [the other](https://github.com/boxd-sh/virtax/issues/2141) is to be in the release after it |

## Where it helps, and where it does not

**It needs**

- **Clang's OpenMP.** GCC's makes other calls, which Tributary does not take.
- **Loops of some 5 seconds or more** on one server, that work more than they write. One of 6.0 s took 4.1 s on two servers, and no less on three. One that filled a gigabyte in 46.2 s took 35.3 s on two.
- **A fast pool,** since each copy elsewhere brings the machine's memory over from it. On one cloud disk of 165 MB/s, a loop of 5.3 s took 12.2 s on three servers.
- **A program that is right with any number of threads,** as OpenMP programs should be. One that counts on having four gets the answer of eight, or of more.

**It leaves alone** short loops, regions whose threads wait for each other, and any program with timers or threads of its own. Before a loop's first fork, a child of the process tries a few iterations: if it is too short, or would be refused, it stays at home until it has grown long enough.

**Its limits:** one such program to a machine, since whatever else runs there is copied and then stopped; 500 forks of a machine in all, as virtax can keep 64 MiB of its pool for each; and the copies of four regions at one time.

**It does not see** atomics that read in one iteration what another writes, nor writes to memory that libc made for itself, as `realpath` and `open_memstream` do. The [head of the library](guest/tributary.c) lists the rest.

## Use it on a cluster of yours

1. Build the library where your program is built, and put it in the machine's image: `clang -O2 -fPIC -shared -o tributary.so guest/tributary.c -ldl -lpthread`
2. Add the host service to `cluster.toml` and run `virtax-install up`. Its image is `host/service.mjs`, `node_modules` and a `node` program; [lib.sh](lib.sh) builds it.

   ```toml
   [[cluster.host_services]]
   name = "tributary"
   at = "10.64.255.200"
   image = "registry.example.com/tributary:1"
   command = ["/node", "/var/lib/virtax/services/host/tributary/files/service.mjs"]
   variables = { VIRTAX_API = "10.0.0.10", VIRTAX_API_KEY = { store = "sto_...", name = "key" } }
   ```
3. Start the program with `TRIBUTARY=2 LD_PRELOAD=/tributary.so LD_BIND_NOW=1`, and `OMP_NUM_THREADS` set to the machine's processors. `TRIBUTARY_STATS=1` says of each region whether it was merged, or why it ran at home. (G'MIC gets less out of it without `OMP_NUM_THREADS`: it then sets the number itself, and a program that does so gets its loops in larger pieces.) On x86-64 also set `KMP_AFFINITY=disabled`, with or without Tributary: libomp 21 stops at an assertion of its own as it reads the processors of a virtax machine.

## Check it yourself

| | Needs | What it shows |
|---|---|---|
| `test/merge.sh`, `test/holes.sh`, `test/lost.sh` | Linux, `clang`, `libomp-dev`, and two minutes | The merge, the 61 programs, and copies that die, with processes in place of machines. No virtax |
| `./programs.sh` | An empty Ubuntu server with KVM and kernel 6.17 or later, `sudo apt install docker.io jq gcc clang libomp-dev libpng-dev nodejs npm`, and its user in the group `docker`. It installs virtax, which has no uninstall | XSBench, [smallpt](https://www.kevinbeason.com/smallpt/) and G'MIC, unchanged, on copies of a real machine: the same checksum, and the same pictures byte for byte |
| `./test.sh` | The same | 20 forks from inside a function call |
| `./speed.sh`, `./others-speed.sh`, `./crash.sh` | Two workers. [cloud/gcp.sh](cloud/gcp.sh) and [mac/](mac) make them | The times above, and the power cut |

Without a server: fork this repository, allow workflows under *Actions*, and run **prove**. One of GitHub's free runners becomes a virtax cluster of one, merges three programs, and runs the 61 and the twelve. It shows that the answers are right, not how fast it is.

[docs/tests.md](docs/tests.md) has every test's rule, result and failure, and [results/](results) has the records.

## What came before

[SnowFlock](https://sysweb.cs.toronto.edu/publications/86) (EuroSys 2009) forked virtual machines across a cluster, and threw the clones' memory away. [Determinator](https://pdos.csail.mit.edu/6.828/2010/readings/determinator.pdf) (OSDI 2010) gave each thread a workspace of its own and merged them. Tributary puts the two together, for unchanged OpenMP programs on virtax.

## Licence

[MIT](LICENSE), but for the kernel module in [mac/cmo](mac/cmo), which is GPL-2.0-only. It is only for running the tests on a Mac.
