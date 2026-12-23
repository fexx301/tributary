# Tributary

**Fork a running program across every server. Get one program back.**

virtax can fork a running machine onto another server in a fraction of a second. Tributary adds the other half: it merges the forks' memory back into the one they came from.

An unchanged program reaches a parallel loop. Tributary takes a point of its machine, starts a copy on each server, gives each a share of the loop, and puts what they wrote into the original's memory. The program goes on, and never learns that it was somewhere else.

| XSBench, unchanged, default size | Seconds (three runs) |
|---|---|
| One machine with all 8 processors of a server | 58.8, 59.2, 59.6 |
| Tributary on two such servers | 35.8, **36.0**, 37.0 |

1.63 times as fast, with everything counted: the point, the copies' start, their work, sending it back and the merge. The checksum is valid each time. Google Cloud, virtax 0.1.19, 23 December 2026, on [an earlier version of the library](docs/tests.md#third-test-is-it-faster).

Built from nothing for the virtax holiday hackathon, from 23 December 2026.

## What happens at a loop

1. The program calls `__kmpc_fork_call`, as every program built with Clang's OpenMP does. [tributary.so](guest/tributary.c), preloaded, takes the call and asks the host service for copies.
2. The [host service](host/service.mjs) learns from its worker who is asking, takes a point, and starts one machine from it on each worker. No machine holds a key, and none can fork another.
3. Each copy wakes inside the same call and learns its number from its own name. It runs its share of the iterations with the program's own OpenMP, on all its processors.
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

## A server dies in the middle

A copy says every 300 ms that it lives. After 3 seconds of silence, the original has it started again from the same point, on a server that did not lose it. The original has not changed while it waited, so the new copy does the very same work. We cut a worker's power in the middle of a run, and [the checksum was the same](docs/tests.md#when-a-server-dies). The original's own server is not covered.

## It is right, or it runs at home

A merge that is wrong without a word would be worse than none. So a loop is merged only if the library can vouch for it, and otherwise runs in the original as if the library were not there.

- **If two copies changed the same 8 bytes,** nothing is applied.
- **Each copy rehearses first,** on one thread with no iterations. If that writes anything, the loop is not all the region does.
- **Each copy works under a seccomp filter.** Reading a file or sending a packet ends its answer.
- **Barriers, locks, tasks, nested regions, `rand` and more** are refused by name as they are met.

Every test of ours passed on the first version. Then we set out to break it, and wrote 24 small programs: it got **39 of 48 runs wrong**. They are in [test/holes/](test/holes), and all 48 are right now.

## Where it helps, and where it does not

- Programs built with **Clang's** OpenMP. GCC's makes other calls, which Tributary does not take.
- Loops that take **some 12 seconds or more** on one server. A 6-second one got slower: about 6 seconds go into the point, the start and the first touch of each page.
- Loops that read a lot and write less. After a point, the first write to each page costs the original a copy of it.
- Not seen: atomics that read in one iteration what another writes. The [head of the library](guest/tributary.c) lists what else.

## Run it

| | Needs | What it shows |
|---|---|---|
| `test/merge.sh`, `test/holes.sh`, `test/lost.sh` | Linux, `clang`, `libomp-dev` | The merge, the 24 programs, and copies that die, with processes in place of machines. No virtax. About a minute |
| `./programs.sh` | An empty Ubuntu server with KVM and kernel 6.17 or later. It installs virtax, which has no uninstall | XSBench and [smallpt](https://www.kevinbeason.com/smallpt/), unchanged, on copies of a real machine: the same checksum, and the same picture byte for byte |
| `./test.sh` | The same | 20 forks from inside a function call |
| `./speed.sh`, `./crash.sh` | Two workers. [cloud/gcp.sh](cloud/gcp.sh) and [mac/](mac) make them | The times above, and the power cut |

All but the last row run on GitHub at every push that touches them. [docs/tests.md](docs/tests.md) has every test's rule, result and failure; [results/](results) has the records.

## What came before

[SnowFlock](https://sysweb.cs.toronto.edu/publications/86) (EuroSys 2009) forked virtual machines across a cluster, and threw the clones' memory away. [Determinator](https://pdos.csail.mit.edu/6.828/2010/readings/determinator.pdf) (OSDI 2010) gave each thread a workspace of its own and merged them. Tributary puts the two together, for unchanged OpenMP programs on virtax.
