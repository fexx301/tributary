<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="Tributary" src="docs/assets/logo-light.svg" width="380">
  </picture>
</h1>

<p align="center"><strong>Fork a running program across every server. Get one program back.</strong></p>

<p align="center">
  <a href="#what-happens-at-a-loop">How it works</a> ·
  <a href="#a-server-dies-in-the-middle">A server dies</a> ·
  <a href="#we-attacked-it">How we attacked it</a> ·
  <a href="#for-judges">For judges</a> ·
  <a href="#check-it-yourself">Check it yourself</a> ·
  <a href="#use-it-on-a-cluster-of-yours">Use it</a>
</p>

<p align="center">
  <a href="https://github.com/fexx301/tributary/actions/workflows/merge.yml"><img alt="Merge, holes and crashes" src="https://github.com/fexx301/tributary/actions/workflows/merge.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/fexx301/tributary/actions/workflows/test.yml"><img alt="On real virtax machines" src="https://github.com/fexx301/tributary/actions/workflows/test.yml/badge.svg?branch=main"></a>
</p>

**Three servers clean this photograph together. The program that does it was written for one, and nobody changed it. In the middle we cut the power of one of them. The file comes out the same, byte for byte, and still sooner than from one healthy server.**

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

<sub>From one [recorded run](results/2026-12-24-after-the-fixes/last/power-cut.txt), shortened: some settings that the run needs are left out ([how to use it](#use-it-on-a-cluster-of-yours)). The photograph is a part of [Earthrise](https://commons.wikimedia.org/wiki/File:NASA-Apollo8-Dec24-Earthrise.jpg), taken by Bill Anders of Apollo 8 on 24 December 1968, with noise added by us. [G'MIC](https://gmic.eu) is the image processor behind plug-ins for GIMP and Krita.</sub>

A program that needs more processors than its server has can be **rewritten** to pass messages, or it can **wait**, while the servers beside it sit idle. [virtax](https://virtax.dev) can start a copy of a running machine on another server, memory and all, but then you have several programs. Tributary makes them one again: at a parallel loop the machine is copied to every server, each copy does a share, and what they wrote is merged into the original's memory. The program goes on, and never learns that it was somewhere else.

| Unchanged program | Fastest server alone | Two servers | Three | Speed |
|---|---|---|---|---|
| G'MIC cleans the photograph | 60.7 s | 42.9 s | **31.3 s** | 1.9 × |
| The same, and **the power of one server cut** | 60.7 s | | **43.9 s** | 1.4 × |
| [RSBench](docs/others.md), how neutrons meet matter | 84.5 s | 45.6 s | **30.4 s** | 2.8 × |
| [miniBUDE](docs/others.md), docks a molecule to a protein | 147.4 s | 81.0 s | **54.1 s** | 2.7 × |
| XSBench, neutrons again, in another way | 56.1 s | 31.8 s | **21.7 s** | 2.6 × |

Each gave the same file, checksum or energies as on one server. The time has everything in it: the copies' start, their work, sending it back and the merge. **With six servers,** of 4 processors each, RSBench was 5.0 times as fast as on the fastest of them alone, miniBUDE 3.8, XSBench 3.6 and the photograph 3.5 times; [of XSBench we had asked 4](docs/tests.md#fourteenth-test-six-servers). **Not every program gains:** of [twelve that others wrote](#programs-that-others-wrote), all gave the right answer, three were faster, and nine stayed on one server.

- **It is right, or it stays at home.** What the library cannot vouch for runs where it was, as if Tributary were not there. We wrote [61 programs to get a wrong answer out of it](#we-attacked-it), and say [what it still does not see](#where-it-helps-and-where-it-does-not).
- **It survives a server,** and if you ask for it [the program's own](#when-the-programs-own-server-dies): another server takes the program over in the middle of its loop.
- **Nothing in virtax is changed.** It is a [host service](host/service.mjs) of 590 lines and a [library](guest/tributary.c) to preload.
- **See for yourself:** one of GitHub's free runners [does it in front of you](#check-it-yourself), and says whether it was right.

<sub>Servers: `n2-standard-8` of Google Cloud, 8 processors each, in which virtax's machines are nested; the pool is on two NVMe disks of a fourth. RSBench and miniBUDE ran on virtax 0.1.20, the rest on 0.1.19. Times: the photograph's are medians of three, the others' the better of two. The photograph's rules were [committed before its runs](docs/tests.md#ninth-test-the-same-after-the-fixes), and that page has the runs that missed them too: the same morning, three servers were no faster with the photograph than one.</sub>

Built for the [virtax holiday hackathon](https://virtax.dev/hackathon/). All of it was written from 23 December 2026 on; there is no earlier code.

## What happens at a loop

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/timeline-dark.svg">
  <img alt="Timeline of one run of XSBench: 21.7 seconds on three servers with Tributary, 56.1 on the fastest of them without" src="docs/assets/timeline-light.svg" width="100%">
</picture>

1. The program calls `__kmpc_fork_call`, as every program built with Clang's OpenMP does. [tributary.so](guest/tributary.c), preloaded, takes the call and asks the host service for copies.
2. The [host service](host/service.mjs) learns from its worker who is asking, takes a point, and starts one machine from it on each worker. No machine holds a key, and none can fork another.
3. Each copy wakes inside the same call and learns its number from its own name. It runs its share of the iterations with the program's own OpenMP, on all its processors. Loops are dealt out by the original, piece by piece, so the copy that woke first does more, and none waits for the one with the hardest part.
4. It sends the pages it wrote straight to the original, whose address it still has in memory.
5. The original has been waiting, so its memory is exactly what every copy started from. It takes each page from the copy that wrote it, folds the reductions, and returns from the call.

## What each part of virtax does here

| Without | What breaks |
|---|---|
| Points with memory | A copy would need the heap, the stack and libomp's threads shipped to it and rebuilt |
| Copy-on-write memory | A copy beside the original would cost all of its memory again |
| Placement, and points kept in the pool | No copy on another server, and no second try when a server dies |
| A network of the machines' own | A copy could not answer the original directly |
| Host services and `WhoIs` | Each machine would need an API key to fork itself |
| Points that outlive their server | The program would be gone with its own server. But in the point it waits for its copies, so a machine made from it elsewhere goes on in its place, inside the same call ([if you ask for it](#when-the-programs-own-server-dies)) |
| A service on every server, and the control API | Nobody would be left to make that machine, or could tell a server that is dead from a program that has ended |

## It is right, or it runs at home

A merge that is wrong without a word would be worse than none. So a loop is merged only if the library can vouch for it. Otherwise it runs in the original.

- **If two copies changed the same 8 bytes,** nothing is applied.
- **Each copy rehearses first,** on one thread with no iterations. If that writes anything, the loop is not all the region does.
- **Each copy works under a seccomp filter.** Reading a file or sending a packet ends its answer.
- **Barriers, locks, tasks, nested regions, `rand` and more** are refused by name as they are met.

## We attacked it

The first version passed every test we had. Then we set out to get a wrong answer out of it, and wrote 24 small programs. It got **39 of 48 runs wrong**, each time saying "merged". Four of them:

| The program | Right | It said |
|---|---|---|
| [Allocates in one loop, fills it in the next](test/holes/01-second-region-writes-memory-a-region-allocated.c) | 1998000 | 0 |
| [Calls a function that has a loop of its own](test/holes/02-nested-region-shared-out-twice.c) | 10000 | 5000 |
| [Has each thread count itself in a reduction](test/holes/08-work-of-each-thread-in-a-reduction.c) | 1004 | 1009 |
| [Reads a shared file inside the loop](test/holes/04-reads-a-shared-file.c) | 499500 | 124750 or 125250 |

Then we did it again, five times. Each time there was more: 36 programs that were wrong, crashed or hung, or came close to it. All 60 are right now, or run at home, and they run at every change to the library, with one more that guards what we have since allowed. We do not claim that there is no other. What it still does not see is under [where it does not help](#where-it-helps-and-where-it-does-not).

## Programs that others wrote

XSBench, smallpt and G'MIC are what this was built with, so they say little about the next program. So we set down a list of [twelve more](docs/others.md), and the rule for them, before the runs that count; five had been tried with small problems the night before: RSBench, miniBUDE, lavaMD, srad, CoMD, LULESH, HPCG, STREAM, NPB EP, FastTree, tinyraytracer and llama2.c. All build unchanged and give the right answer, also with every loop forced to be shared out, 12,512 in all. On three real servers RSBench was 2.8 times as fast as on the fastest of them alone, miniBUDE 2.7 times, and lavaMD 1.5 times: 64.7 s became 42.6 s. Its loop is 2.1 times as fast, and then it writes a file of 256 MB, on one server.

**The other nine gain nothing, and stay on one server.** For eight that is [how short their loops are](docs/others.md#why-nine-stay-at-home), whatever the library could follow; in the ninth, EP, threads wait for each other.

## A server dies in the middle

A copy says every 300 ms that it lives. After 3 seconds of silence, the original has it started again from the same point, on a server that did not lose it. The original has not changed while it waited, so the new copy does the very same work. We cut the power of one of three servers while G'MIC worked on the photograph. The file was [the same](docs/tests.md#ninth-test-the-same-after-the-fixes), after 43.9 s; one server without Tributary takes 60.7 s. The original's own server is covered too, if you ask for it: see [below](#when-the-programs-own-server-dies). If the program itself is ended in the middle, its copies notice within 30 seconds and have themselves removed.

### When the program's own server dies

With `TRIBUTARY_HEIR=1` the program outlives that as well, from its first region on. The point of a region is in the pool, and in it the original waits for its copies. So when a copy does not reach it any more, and its server is dead or has begun anew, the host service beside that copy starts a machine from the point on its own server. It goes on as the original, inside the same call, with new copies, and does that region again. The old machine is stopped, and kept. Between two regions one copy stays on another server, to see it then too.

virtax by itself starts the program from the beginning when its server is back. In our tests on 0.1.19 it could not even do that: the machine's disk was no longer readable after the power cut ([issue 2009](https://github.com/boxd-sh/virtax/issues/2009), which others had already reported).

We cut the power of the program's server at a random moment, and the program went on to the right answer. [How often, and what failed on the way](docs/tests.md#eleventh-test-the-server-dies-at-any-moment).

- **Off unless you ask,** because it puts another machine in the place of yours: with a new id and address, and what it prints is in the new machine's log. Run the program as the machine's own command.
- **It costs time:** 15 to 25 s until it is sure that the server is lost, then what was done since the point. That is one region, or with short ones up to eight.
- **It costs room:** one idle copy on another server, and its point in the pool.
- **Not always:** before the first region is under way nothing keeps the program. And about once in a hundred short regions, or once in some minutes, the copy on watch has to go for a second, so that virtax can merge the layers of the program's memory.
- **A program that ended, or that you stopped or paused, stays so.** But one whose machine you restart yourself looks as after a power cut, and goes on in another.
- **A server that is only cut off** still has the old program on it until it is back. The two do not meet, and the old one is stopped then.

## For judges

| You look at | Where to see it |
|---|---|
| **What it does with virtax** | [What each part of virtax does here](#what-each-part-of-virtax-does-here), and the [host service](host/service.mjs): points, placement, private networks, `WhoIs` and the control API, in 590 lines |
| **How hard the problem is** | [guest/merge.h](guest/merge.h), the merge, in 140 lines. Then `__kmpc_fork_call` in [guest/tributary.c](guest/tributary.c): what happens at a loop, from start to end. The head of that file says how to read the rest. [We attacked it](#we-attacked-it) is what makes it hard |
| **How well it is built** | `test/merge.sh`, `test/holes.sh` and `test/lost.sh`: 270 checks in about two minutes, with no virtax. [docs/tests.md](docs/tests.md) has each rule and the date it was set, and the runs that failed |
| **virtax itself** | [What we ran into](docs/virtax-notes.md): what cost us time and may cost the next person the same |

## Where it helps, and where it does not

- Programs built with **Clang's** OpenMP. GCC's makes other calls, which Tributary does not take.
- Loops that take **some 5 seconds or more** on one server. One of 6.0 s took 4.1 s on two, and no less on three.
- **A fast pool.** Each copy on another server brings the machine's memory over from it. With the pool on one cloud disk of 165 MB/s, the same loop took 6.5 s on two servers and 12.2 s on three.
- Short loops do no harm. Before a loop's first fork, a child of the process tries a few of its iterations: if it is short, or would be refused, it stays at home, until it has grown long enough. A machine is forked 500 times at most, since virtax keeps 64 MiB of its pool for each, and has the copies of no more than four regions at one time.
- Loops that work more than they write. One that filled a gigabyte in 46.2 s took 35.3 s on two servers, and 38.5 s on three.
- Programs that are right with any number of threads, as OpenMP programs should be. One that counts on having four gets the answer of eight, or of more.
- A plain loop whose iterations take unequally long is dealt out in small pieces only if the program never asks how many threads there are, and does not set it. G'MIC sets it unless `OMP_NUM_THREADS` is set, so set that.
- Regions written for one thread, or where one thread waits for another, run at home. So does all of a program with timers or threads of its own.
- One such program to a machine. What else runs there is copied too: a copy stops it as soon as it wakes, but not before.
- Not seen: atomics that read in one iteration what another writes, and writes to memory that libc made for itself, as `realpath` and `open_memstream` do. The [head of the library](guest/tributary.c) lists what else.

## Use it on a cluster of yours

1. Build the library where your program is built: `clang -O2 -fPIC -shared -o tributary.so guest/tributary.c -ldl -lpthread`, and put it in the machine's image.
2. Add the host service to `cluster.toml` and run `virtax-install up`. Its image is `host/service.mjs`, `node_modules` and a `node` program; [lib.sh](lib.sh) builds it.

   ```toml
   [[cluster.host_services]]
   name = "tributary"
   at = "10.64.255.200"
   image = "registry.example.com/tributary:1"
   command = ["/node", "/var/lib/virtax/services/host/tributary/files/service.mjs"]
   variables = { VIRTAX_API = "10.0.0.10", VIRTAX_API_KEY = { store = "sto_...", name = "key" } }
   ```
3. Start the program with `TRIBUTARY=2 LD_PRELOAD=/tributary.so LD_BIND_NOW=1`. `TRIBUTARY_STATS=1` says of each region whether it was merged, or why it ran at home. Set `OMP_NUM_THREADS` to the machine's processors, and on x86-64 `KMP_AFFINITY=disabled`, with or without Tributary: libomp 21 stops at an assertion of its own as it reads the processors of a virtax machine.

## Check it yourself

**On GitHub, without a server:** fork this repository, allow workflows under *Actions*, choose **prove** and press *Run workflow*. One job makes the runner into a virtax cluster of one, copies the machine of three programs and merges them; the other runs all the programs that were written to break it, and the twelve that others wrote. The page of the run ends with `PROVEN`, or with what was not. One runner is one server, so it shows that the answers are right, and not how fast it is, nor a server that dies.

**On servers of your own:**

| | Needs | What it shows |
|---|---|---|
| `test/merge.sh`, `test/holes.sh`, `test/lost.sh` | Linux, `clang`, `libomp-dev` | The merge, the 61 programs, and copies that die, with processes in place of machines. No virtax. About two minutes |
| `./programs.sh` | An empty Ubuntu server with KVM and kernel 6.17 or later, `sudo apt install docker.io jq gcc clang libomp-dev libpng-dev nodejs npm`, and its user in the group `docker`. It installs virtax, which has no uninstall | XSBench and [smallpt](https://www.kevinbeason.com/smallpt/), unchanged, on copies of a real machine: the same checksum, and the same picture byte for byte |
| `./test.sh` | The same | 20 forks from inside a function call |
| `./speed.sh`, `./others-speed.sh`, `./crash.sh` | Two workers. [cloud/gcp.sh](cloud/gcp.sh) and [mac/](mac) make them | The times above, and the power cut |

All but the last row run on GitHub at every push that touches them. [docs/tests.md](docs/tests.md) has every test's rule, result and failure; [results/](results) has the records.

## What came before

[SnowFlock](https://sysweb.cs.toronto.edu/publications/86) (EuroSys 2009) forked virtual machines across a cluster, and threw the clones' memory away. [Determinator](https://pdos.csail.mit.edu/6.828/2010/readings/determinator.pdf) (OSDI 2010) gave each thread a workspace of its own and merged them. Tributary puts the two together, for unchanged OpenMP programs on virtax.

## Licence

[MIT](LICENSE), but for the kernel module in [mac/cmo](mac/cmo), which is GPL-2.0-only. It is only for running the tests on a Mac.
