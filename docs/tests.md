# The tests, in the order they were made

Each pass rule was written and committed before its first run. Failures are kept.

## First test: can a program fork its own machine?

A C program inside a [virtax](https://virtax.dev) machine calls `machine_fork(4)`. A host service learns who is calling from the worker, captures the machine, and starts four machines from the point. The call returns in all four, each with its own number, and in the original.

The pass rule, written before the first run:

- 20 calls in a row, by one machine, and every one of them complete;
- in each, four different machines return from the call, numbered 0 to 3;
- each still holds the random value the program put on its heap just before the call, and never sent anywhere;
- the original returns from the call as well, and is never restarted;
- all four are back within 2 seconds of the call.

**Passed on 23 December 2026**, on virtax 0.1.19, on two of GitHub's runners (2 processors, machines nested in a virtual server). [The records](../results/2026-12-23-one-server).

| | Ubuntu 24.04 | Ubuntu 26.04 |
|---|---|---|
| Calls complete and right | 20 of 20 | 20 of 20 |
| All four copies back: median | 0.71 s | 0.77 s |
| All four copies back: slowest | 2.00 s | 1.16 s |

- The slowest call sits on the limit. Calls 0, 8 and 15 are slow on both runners, and all of that is the wait for the point to be ready. I have not found out why.
- After 20 calls, with every copy, point and disk removed, 2.4 to 3.0 GiB of the pool stays in use, and still does 20 s later. An earlier run with a 4 GiB pool ran out after 8 and 15 calls.
- One server, so this says nothing about speed, or about a copy on another server.

**Since then** both are explained. The pool's space belongs to the original, whose memory is kept in a layer for each point: it was 3.2 GiB while the original was there and nothing after it was removed. As for the slow calls, a worker merges a machine's layers of memory once it has 8, and the next point saves all of it again. `longest = 32` in the cluster file puts that off. The first call was slow because the first point saves everything. A program now says at its start that it will fork, the host service takes a point then and gives it up, and the calls are timed from there on. That is a change to what the test measures, made after it had passed.

## Second test: do copies on another server send their work home?

The same program on two workers. The original runs on the first, and `machine_fork(4)` puts two copies beside it and two on the other worker. Each copy does a quarter of 16 MiB of work and sends it straight to the original, whose address it still has in memory.

The pass rule, written before the first run:

- 20 calls in a row, by one machine, every one complete, and the original never restarted;
- in each, two of the four copies wake on the other worker. The cluster and the worker itself must both say so;
- every copy still has the original's random value from just before the call;
- the original, checking all 2,097,152 words after the merge, finds none wrong;
- all four are back within 2 seconds of the call.

It makes no claim about speed.

**Not passed, on time alone (23 December 2026).** [The records](../results/2026-12-23-two-servers). Everything but the time limit held, in 20 calls of 20:

| | |
|---|---|
| Calls complete and right | 20 of 20 |
| Copies that woke on the other worker | 40 of 80, two in each call |
| Wrong words after the merge | 0 |
| All four copies back: median (slowest) | **3.13 s (3.42 s), over the 2 s limit in every call** |
| All work merged: median | 3.37 s |

The servers were three virtual ones on one Mac laptop, with two ways round faults of that setup, which a server of its own should not need: [mac/worker.sh](../mac/worker.sh) says what they are. One of them makes every interrupt slower. The copies are placed 0.2 s after the call; the rest is their waking up and answering. The original also takes the copies one after the other, so each one waits for the ones before it.

The same program on one server, on GitHub's runners: 20 of 20 right on both, but only one of the two within the limit ([records](../results/2026-12-23-one-server-with-work)).

## Third test: is it faster?

[tributary.so](../guest/tributary.c) runs the parallel loops of an unchanged program, built with Clang's OpenMP, on copies of its machine. Two Google Cloud servers of 8 processors each run [XSBench](https://github.com/ANL-CESAR/XSBench), a neutron transport benchmark, unchanged, by turns on one machine with all of a server's processors, and through Tributary on two copies of that machine, one on each server.

The pass rule, written before the servers were made:

- the time is the one XSBench prints for its parallel region. With Tributary that holds everything: the capture, the copies' start, their work, sending it back and the merge;
- the work is sized so that one server needs about a minute; the benchmark's default size is reported as well;
- three pairs, by turns; **the median with Tributary against the fastest run without it: at least 1.5 times as fast is a pass**;
- the checksum is the same in every run.

**Passed on 23 December 2026: 1.63 times as fast.** Two `n2-standard-8` servers in Google Cloud, machines nested in them, virtax 0.1.19, XSBench at its default large size. [The records](../results/2026-12-23-speed-two-gcp-servers).

| | Seconds | Checksum |
|---|---|---|
| One machine with all 8 processors of a server | 58.8, 59.2, 59.6 | 952131, valid |
| Tributary, on two servers | 35.8, **36.0**, 37.0 | 952131, valid |
| For comparison: the server itself, without virtax (one run) | 52.7 | 952131, valid |

- Against the server without virtax, two servers are 1.46 times as fast.
- **Short work is slower.** A tenth of the size takes 6.0 s on one server and 9.2 to 9.5 s on two. About 6 s go into the point (1.5 to 3 s), starting the copies, and their first touch of each page, so a region should take some 12 s or more on one server before this pays.
- **The copy on the other server ended 2.6 to 5.2 s after the one beside the original,** which then had nothing to do. It first has to bring the machine's memory over. These runs gave each copy half of the loop. The library has since come to deal out a loop like this one, piece by piece, and to start the copy beside the original without waiting for the pool. Neither is in the times above.
- This is a kind case: XSBench reads a lot and writes almost nothing, 14 KB came back. A program that writes much has more to send and to merge, and I have not timed one.
- A first formal run was stopped in its second pair by a fault of mine, since fixed: a second program on one machine was told its fork had already been made.

## Fourth test: the library as it is now

Written on 23 December 2026, before the servers for it were made. They are of the same kind as in the third test, with the same storage.

- **XSBench again,** by the third test's rule: at least 1.5 times as fast, every checksum the same. The point of it is the change: loops are dealt out now, and the copy beside the original starts sooner.
- **A picture:** [smallpt](https://www.kevinbeason.com/smallpt/), unchanged, renders one on one server and on two, by turns, three times each, with samples enough for about a minute on one. The picture is the same in all six, byte for byte; the median on two servers is at least 1.5 times as fast as the fastest on one.
- **Two servers, the calls alone:** the second test, by its own rule, which it did not pass on a laptop.
- **A server's power cut,** in the middle of XSBench at its default size: the same checksum, merged, and the original never restarted.

**Three passed on 23 December 2026, and one did not.** [The records](../results/2026-12-23-second-run-gcp).

| | One server | Two servers | |
|---|---|---|---|
| XSBench | 56.8, 57.3, 57.8 s | 32.4, **32.6**, 34.0 s | **1.74 times as fast**, checksum 952131 in all. Passed |
| The picture | 40.7, 40.9, 41.2 s | 22.7, **23.2**, 24.3 s | **1.75 times as fast**, the same picture in all. Passed |
| A server's power cut 10 s into the copies' work | 59.1 s | 62.2 s | Checksum 952131, valid. Passed |
| 20 calls, half of the copies elsewhere | | median 1.73 s, slowest 2.05 s | 20 of 20 right, 17 within 2 s. **Not passed** |

- **Dealing out works.** In each XSBench run the two copies ended within 14 ms of each other. Before, the first had waited 2.6 to 5.2 s for the second.
- **The picture took 41 s on one server, not a minute.** The samples were worked out from a run of 2.6 s, in which starting the program weighs more.
- **Short work is still slower:** 5.9 s on one server, 6.6 and 7.1 s on two. It was 9.2 to 9.5 s before.
- **The calls take longer the more there have been.** A copy beside the original was back after about 0.5 s in most calls. One on the other server took about 0.13 s longer with each call, that is with each layer of the original's memory, until the worker merged them. I had told it to merge at 32 layers, and then the 20th call took 3.7 s and 7 were within the limit. The row above is with virtax's own 8, which I have gone back to. Both runs were right in every call.
- **A first run of the calls does not count.** The script took rounds of the programs before it for its own.

## Fifth test: three servers, and a gigabyte

Written on 23 December 2026, late in the evening and before its servers were made. The library has changed much since the fourth test, so that is timed again; and "every server" had only ever been two. Three workers of the same kind, and the same storage. All by turns, each number a median of three against the fastest of three on one server.

- **XSBench** on two servers at least 1.5 times as fast, on three at least 2 times. Every checksum the same.
- **The picture** on two servers at least 1.5 times as fast, on three at least 2 times. The same picture in all, byte for byte.
- **A gigabyte:** [a program of mine](../test/gigabyte.c) that fills 1 GiB with numbers, each worked out in a thousand steps, so that nearly all it does has to be sent and merged. The checksum is the same in all. How fast it is I do not know, and will say.
- **The power of one of three servers cut** in the middle of XSBench: the same checksum, merged, and the original never restarted.

**Two passed on 23 December 2026, and one did not.** Virtax's pool was on the one cloud disk of the control server. [The records](../results/2026-12-23-third-run-gcp).

| | One server | Two | Three | |
|---|---|---|---|---|
| XSBench | 47.8, 48.3, 51.1 s | 27.5, **29.3**, 31.6 s | 25.0, **28.7**, 28.9 s | 1.63 and 1.67 times. **Not passed:** three should be 2 |
| The picture | 52.3, 52.5, 54.0 s | 28.8, **29.1**, 30.2 s | 21.1, **22.4**, 23.7 s | 1.80 and 2.33 times. Passed |
| A gigabyte | 46.2, 46.7, 75.1 s | 47.8, **51.0**, 56.9 s | 64.7, **65.2**, 82.2 s | The same checksum, and slower |
| One of three servers cut | 52.6 s | | 34.2 s | The same checksum. Passed |

## Sixth test: the same, with a pool that is not the slowest part

Written on 23 December 2026, while the fifth test was still running and after its XSBench runs had missed the rule for three servers. All three copies ended together, so none had waited for another; but the control server's one disk, which holds the pool, was read at 165 MB/s all the while, which is the most that Google gives a disk of that size. Each copy on another server brings the machine's memory over from there.

So the fifth test is run again with one change: the pool lies on two NVMe disks of the control server's own, and that server is an `n2-standard-4`. The rules are the fifth's. If XSBench misses them again, the pool was not the reason, and this page will say so.

**All passed, in the night to 24 December 2026.** [The records](../results/2026-12-23-fourth-run-gcp).

| | One server | Two | Three | |
|---|---|---|---|---|
| XSBench | 58.4, 58.8, 58.9 s | 26.9, **27.0**, 28.2 s | 20.0, **20.4**, 21.6 s | 2.16 and 2.87 times. Passed |
| The picture | 59.0, 59.0, 59.4 s | 29.2, **29.3**, 29.8 s | 20.6, **20.8**, 20.8 s | 2.02 and 2.84 times. Passed |
| A gigabyte | 46.2, 73.7, 75.9 s | 33.8, **35.3**, 36.2 s | 34.8, **38.5**, 43.3 s | 1.31 and 1.20 times, the same checksum |
| One of three servers cut | 58.2 s | | 35.5 s | The same checksum. Passed |

- **These numbers flatter Tributary.** Two servers cannot be more than twice as fast as one, unless they are not alike. So the same XSBench was run alone on each server, twice: 58.7 s on the first, where the program lives, **44.1 s on the second**, 58.2 s on the third. All are `n2-standard-8` with a processor of the same name. Against the fastest, two servers are 1.63 times as fast and three 2.16 times. That is still within the rule, and it is what I count.
- **What the servers can do together** is 25.2 s on two and 17.6 s on three, so Tributary reaches 93% and 86% of it.
- **The other rows are against the first server only.** I did not run them on each. If the second is as much faster there, the picture is 1.5 and 2.1 times as fast, and the gigabyte no faster on two servers than on that one.
- The third, fourth and fifth tests have the same gap: I had not looked whether the servers were alike.
- **The gigabyte** gains little. A copy's first write to a page has to bring over what was there, all that was written comes back, and 1 GB is merged in 2 to 4 s. The program alone got slower too after the first points were taken of its machine.
- **Short work pays now:** 6.0 s on one server, 4.1 s on two and 4.0 s on three. In the fifth test it was 5.3, 6.5 and 12.2 s.

## Seventh test: a photograph

Written on 24 December 2026, before its servers were made: three workers and a pool on NVMe, as in the sixth test. The photograph is [Earthrise](https://commons.wikimedia.org/wiki/File:NASA-Apollo8-Dec24-Earthrise.jpg), which Bill Anders of Apollo 8 took on this day in 1968, at 2400 by 2400 with noise added to it. [G'MIC](#a-program-that-people-use), unchanged, takes the noise out, with settings for about a minute on one server.

- **The file is the same in every run,** byte for byte: alone, on two servers and on three, three times each by turns. Two of its seven loops have a barrier, take 3 ms and run at home, as I saw in a rehearsal; the one that takes nearly all the time has to be merged.
- **Each server is timed alone,** twice, and the fastest of them is what counts. Three servers are at least 1.5 times as fast. That is less than was asked of XSBench: reading the picture, writing it and four short loops are one server's work, or cost a fork.
- **The power of one of three servers cut** while it works: the same file, and the original never restarted.
- **XSBench once more,** as the library has changed: three servers at least 1.9 times as fast as the fastest of them, every checksum the same.

**It failed, on the photograph's speed.** 24 December 2026. [The records](../results/2026-12-24-photograph).

| | The fastest server alone | Two | Three | |
|---|---|---|---|---|
| The photograph | 60.1 s | 64.9, **69.9**, 70.0 s | 54.1, **60.6**, 61.2 s | The same file in all. **Not passed:** no faster at all |
| One of three servers cut | | | 72.2 s | The same file. Passed |
| XSBench | 53.3 s | 29.3, **29.4**, 29.9 s | 21.2, **21.2**, 21.9 s | 2.5 times, the same checksum. Passed |

The first attempt at this test tested nothing: the script that was to run it ended with the session that had started it, and was started again 50 minutes later. Alone, the three servers took 60.1, 60.5 and 60.6 s for the photograph, and 53.3, 56.2 and 57.6 s for XSBench: this time they were nearly alike.

## Eighth test: the photograph again

Written on 24 December 2026, shortly before noon. The seventh test had failed: the photograph was the same in every run, but three servers took 60.6 s and the fastest of them alone 60.1 s. Two things in the library were why. It gave each copy one half or third of the rows, though some rows take much longer than others; and it forked each of four short loops once, at 4 to 5 s, to learn that they were short. Since then a loop like that is cut into many pieces and dealt out, and a child of the process tries a few iterations first. Changed on these very servers, and tried there three times before this was written: the best of those runs took 35.7 s on three.

The rule is the seventh's: the same file in every run, three servers at least 1.5 times as fast as the fastest of them alone, by turns and three times each; a server's power cut in the middle, with the same file; and XSBench at least 1.9 times as fast, twice each for want of time.

**Passed, all three,** the same day. [The records](../results/2026-12-24-photograph-again).

| | The fastest server alone | Two | Three | |
|---|---|---|---|---|
| The photograph | 60.1 s | 39.6, **40.2**, 40.6 s | 29.5, **30.0**, 30.9 s | 1.5 and **2.0 times**, the same file in all |
| One of three servers cut | | | 42.4 s | The same file |
| XSBench | 53.3 s | 29.4, 29.5 s | 21.0, 21.3 s | 1.8 and **2.5 times**, the same checksum in all |

- **Uneven rows were the main reason.** A static loop gives each thread one stretch, and a program may count on that: what a thread keeps for itself goes from one iteration to the next. So the library does not hand a thread several. If such a loop is all there is in a region, it cuts it into 16 stretches for each thread of each copy, and runs the whole region anew for each, as one more thread would. `test/uneven.c` has both: rows that take a thousand times as long, and a loop that counts on its stretch.
- **Four short loops were the other.** Now a child of the process, which may do nothing but compute, first tries a few iterations here and there, and is thrown away with all it wrote. So a loop that is short, or that would be refused, costs a fraction of a second and no fork.
- What is left: the photograph is read and written by one server, 88 MB come back, and a copy's first write to each page costs it a fault.

## Ninth test: the same after the fixes

Written on 24 December 2026, in the afternoon, before its servers were made. After the eighth test the library changed: three programs that had got a wrong answer are right now, and some that were slow are not ([the reading of 24 December](#never-a-wrong-answer-without-a-word)). None of that was for speed, and none of it should cost any here. The servers, the programs and the rule are the eighth's: the same file in every run, three servers at least 1.5 times as fast as the fastest of them alone; a server's power cut in the middle, with the same file; and XSBench at least 1.9 times as fast. What it gives is written here either way.

**Passed, all three, but the photograph took longer:** 33.3 s on three servers, where the eighth test took 30.0 s. So the library from before the fixes, the one after them and one with a change ran by turns on these same servers, four times each: 31.0, 33.7 and 31.0 s at the median. One of the fixes was the reason. Threads that set up much before a loop got fewer pieces of it, and the limit was 20 ms for a loop of any length; the photograph's was cut into 144 pieces and not 384. Now it is a fiftieth of the time the loop takes. The test was run once more with that, and passed. [The records](../results/2026-12-24-after-the-fixes) of both and of the comparison:

| | The fastest server alone | Two | Three | |
|---|---|---|---|---|
| The photograph | 60.7 s | 41.2, **42.9**, 43.2 s | 31.2, **31.3**, 31.8 s | 1.4 and **1.9 times**, the same file in all |
| One of three servers cut | | | 43.9 s | The same file |
| XSBench | 56.1 s | 31.8, 31.8 s | 21.7, 22.1 s | 1.8 and **2.6 times**, the same checksum in all |

- The photograph is not the eighth test's, byte for byte: `test/earthrise.sh` adds new noise each time it runs. Within a test it is one file.
- A server was held against itself first: 61.1 s for the photograph and 60.5 s for XSBench on the one the program ran on. The table has the fastest of the three, each timed twice.
- XSBench on each server alone did not start at first: virtax could not read the disks of a new image, three of which had been made at the same moment. I did not find out why. Its [issue 1944](https://github.com/boxd-sh/virtax/issues/1944) is about disks made at the same moment too, but with another message, and servers here had also lost their power. `each.sh` makes them one after another now, and with a new image it ran.

## Tenth test: the program's own server dies, with two others left

Written on 24 December 2026, in the evening, before its servers were made. With `TRIBUTARY_HEIR=1` the program goes on in another machine if its own server dies ([how](#when-a-server-dies)). On two servers there is only one left that can do it. Here there are two, which see the loss at the same moment. The servers are the ninth test's.

The rule: G'MIC cleans the photograph on three servers, and the power of the one it runs on is cut in the middle, twice: each time exactly one new original goes on, and the file is the one that G'MIC makes alone. The same four times with XSBench and its checksum. Then `heir-attacks.sh regions` and `twice`. No machine but the old and the new original is left after any of them. It is not a test of speed: how long each takes is only written down.

**Not passed, by one of its parts,** the same evening:

| The power of the program's own server is cut | |
|---|---|
| G'MIC and the photograph, twice, and twice more for a film | The file it makes alone, each time. Done 92 and 90 s after the program began, with a fork for every loop; alone it takes 63.1 s |
| XSBench, four times | Its checksum, each time |
| `twice`: that server, and then the one it went on on | The right checksum |
| `regions`: 30 regions of 0.7 s in quick turn | **The program was lost.** The cut came between two regions, when no copy was there to see it |

Exactly one new original went on each time, though two servers had seen the loss. After that a copy stayed on watch between regions, and the test ran again on new servers: XSBench, `twice` and `stopped` passed, and `regions` three times of four. In the fourth the cut came, by the times, as the watch had been taken away for a second, as it was in every eighth region, so that virtax could merge the layers of the original's memory. Now it stays for some regions, while virtax merges what came after it.

## Eleventh test: the server dies at any moment

Written on 24 December 2026, late in the evening, before its servers were made; they are the tenth test's. The library is the one with that last change.

The rule: a program of 60 regions of some 0.7 s loses its server at a moment chosen at random, eight times, and goes on to the right sum each time. The watch still has to go for about a second once in some hundred short regions, so one loss in the eight, at such a moment, would not be a fault; two would be. 150 regions with nothing done to them are all merged, and a minute after the end no copy is left. All six attacks of `heir-attacks.sh`, XSBench twice and the photograph once give the right answer.

**Passed,** the same night. [The records](../results/2026-12-24-any-moment).

| | |
|---|---|
| The power cut at a random moment, after 6 to 32 of 60 regions | **8 of 8** went on, and gave the right sum |
| 150 regions with nothing done to them | All merged, 0.9 s for one from the 20th to the last; no copy left |
| `twice`, `network`, `paused`, `stopped`, `killed` | As they should. The first run of `long` ran another program by a mistake in the script, and tested nothing |
| XSBench twice, the photograph once | The checksum, and the same file |

**Then it changed again.** While that test ran, somebody who had not written it read the code for the watch, and found eight faults with tests that fail: the watch and a copy of a later region could both make a new original, the watch could be cleared away with the others of its region, and a new original had none in its first. Those are repaired, and the tests are in `host/heir.test.mjs`. So the attacks were made once more, on the same servers, on what had come of it:

| After the reading | |
|---|---|
| At a random moment, five times; `twice`, `stopped`, `paused`, `network`, `killed`; XSBench | All right |
| The photograph | The same file, but **not passed:** two copies of earlier regions were left. Their server had died while it was clearing them away, and virtax started one again with it |

Now all that is left of the old original goes, whatever region it is from. That is the library as it is, and it ran in the servers' last quarter of an hour: the photograph twice, two cuts at random moments, `twice` and `stopped`. **All passed, and nothing was left.** `network`, `paused`, `killed`, XSBench and the 150 regions were not repeated after this last change, which only touches what is cleared away once a new original goes on.

## Twelfth test: virtax 0.1.20

Written on 24 December 2026, shortly before midnight, before its servers were made. All before this was on virtax 0.1.17 to 0.1.19. 0.1.20 came out that evening, and changes how points are taken and layers merged. The servers are the ninth test's, and nothing of the library was changed for it.

The rule: XSBench at least 1.9 times and the photograph at least 1.5 times as fast on three servers as on the one they run on, with the same checksum and file; a copy's server dies, and the program's own: at four random moments, twice in a row, and with the photograph, and each gives the right answer; `long`, `network`, `paused`, `stopped` and `killed` are as they should be.

**Passed, all of it,** in the first hour of 25 December. [The records](../results/2026-12-25-virtax-0.1.20).

| | One server, the one it runs on | Three | |
|---|---|---|---|
| XSBench | 59.0, 63.7 s | 21.9, 22.5 s | **2.7 times,** the same checksum |
| The photograph | 64.0, 66.0 s | 32.0, 32.1 s | **2.0 times,** the same file |
| A copy's server cut | 64.4 s | 45.8 s | The same file |

- The program's own server: at a random moment four times of four, twice in a row, and with the photograph, the right answer each time and nothing left.
- `long`, `network`, `paused`, `stopped` and `killed` as they should.
- The other two servers were not timed alone here, so these numbers are not to be held against the ninth test's, which has the fastest of three. That is what the README shows.
- The checks on one server, which run at GitHub, were not made on 0.1.20. On 0.1.21 they were: see the [fifteenth test](#fifteenth-test-virtax-0121-and-the-host-service-in-steps).

## Never a wrong answer without a word

A region is merged only if the library can vouch for it. Everything else runs in the original, as if the library were not there.

- **The merge.** The original has not changed while it waited, so it is what every copy started from. If two copies changed the same 8 bytes, nothing is applied.
- **A rehearsal.** Each copy first runs its region on one thread with no iterations. If that writes anything, the region does work outside its loops, and is refused.
- **A filter.** A copy works under seccomp. A system call that is not part of a computation, such as one that reads a file or sends a packet, ends its answer.
- **Refused as they are met:** barriers, critical sections and locks, single and master parts, tasks, ordered loops, regions inside regions, `rand`, and asking for the thread's number. A program with threads of its own, thread-local variables or shared mappings is left alone from the start.

An adversarial reading of the first version found 24 small programs for [test/holes/](../test/holes). That version got 39 of 48 runs of them wrong or crashed, though it passed every test there was. After it was rewritten all 48 were right, 84 runs of the other programs too, and `test/holes.sh` keeps it so. (This page said 90 runs for a while. Six were left over from an earlier build on the same server, and were counted again.)

Two more readings the same day found more:

- **Wrong without a word:** pages emptied with `madvise` in a region, `malloc_usable_size`, a reduction that depends on what an earlier loop found, and a region for one thread that goes on from its last iteration. They are programs 25 to 28. Program 29 checks that memory freed between regions is given back.
- **A program that hung for good:** if the fork failed, or the host service was started again in the middle of one, the original waited for ever. Every wait has an end now, and the work is done at home.
- **Machines left behind:** a copy started again just as the lost one answered after all. `host/service.test.mjs` has both cases.

A further reading, on the evening of the same day, was of all that lies around a region, and found programs 30 to 33: loops that an earlier loop chooses, a timer, children with regions of their own, and a thread made the C11 way. It also found that a program which was ended in the middle of a region left its copies running for good. They now ask to be removed when they have not reached the original for 30 s, and `programs.sh` ends one on real machines and sees them gone.

The last reading was made by somebody who had not written the code. It found 20 causes, and programs 34 to 51 show those that a program can meet:

- **Dealing out** cut the chunks of a loop in two, though one thread runs a chunk in order.
- **Pages opened ahead of a write** took a guard page along, and the merge crashed on it.
- **Signals** that came meanwhile were forgotten. They are kept now, and delivered when the region is over.
- **The rehearsal** runs on one thread, and a region could see that, and leave out what it does with several.
- **Freed memory was not used again.** A program that allocates and frees all the time grew without end.
- **Locks, exit handlers and a thread's number** have more names than Tributary had refused.
- **Memory that was not followed:** the program's arguments, and what a constructor allocates in its last call.

It also wrote 420 programs by script: every type of index, schedule and reduction, nested and repeated loops. Each was run with two and three copies, and all 840 runs are right.

A reading on 24 December 2026 was of what had been added that morning, for G'MIC. It found programs 53 to 57, and much that was right but slow:

- **Wrong without a word:** a plain loop is dealt out in pieces, and the region runs anew for each, so to the program every piece is one thread more. One with a place for each thread counted 116 hits of 400 and wrote behind its array. A program that asks for the number of threads, or sets it, gets no pieces now. Two older causes: a `num_threads` clause that its own region had used up came back in the next, and `calloc` took memory for blank that was locked and so had not been given back.
- **Right only because it crashed first:** with `OMP_DYNAMIC=true` libomp gives fewer threads on a busy machine, and copies with teams of different sizes cut the same loop differently. `test/apart.c` has that now.
- **Memory:** a copy did not use again what it freed, and sent it. A loop that needs 256 KiB for each of 4,000 iterations sent 1 GB, and now 0.1 MB (`test/lean.c`). What a copy frees of the original's is freed there too now.
- **Slow at home:** a region that was refused in a copy was forked again at each call, and so was each region after the 256th. A program of 200 regions, each called once, took 12.7 s where it needs 0.34 s alone, and now 0.9 s. Threads that allocate small blocks all the time waited for one lock: 5.1 s where the program alone takes 0.04 s, and now 0.25 s.

Then 570 more programs written by script ran on the library as it is now, 224 of them without any word of the number of threads. All 2,280 runs, with two, three and five copies and with trials, are right, and 11,755 regions were merged in them. These fixes are checked for their answers, and for their speed on three servers in the [ninth test](#ninth-test-the-same-after-the-fixes).

One thing it found is as it was: a program that frees very many small blocks of one size and then needs others keeps the memory of both.

A reading on 25 December 2026 was of all of it, from end to end. It found programs 58 to 61, each of which got a wrong answer from the library of the day before:

- **Wrong without a word, on a real machine too:** memory that a program maps by a system call of its own was not watched. And a system call that writes to memory which is watched fails, for the kernel does not write there: `sched_getaffinity`, or a clock that counts a thread's own time, left nothing behind.
- **A crash after the merge, on a real machine too:** the region made memory larger that libc had made for itself, and only the copy's libc knew where it was then.
- **With processes for copies only:** a library that starts a thread as it is loaded. On a real machine that region was refused.
- **`test/merge.sh` had not run since the night before.** A file that is no program had come to lie beside its programs, and GitHub was told to leave the checks out, as its free minutes were used up. All 142 were right once it ran. And with Node 22 the host service's tests were ended after 60 s: it counts a file of tests as one.
- **Three checks went by the clock or by luck,** and could say wrong where nothing was: how many forks a loop gets on a busy server, the last digits of EP's sums, and how long one service takes to make a new original while others wait for their turn. With the processors kept busy, that last one failed 14 times of 21, and now none of 21.
- **Nothing kept a machine from asking for more and more copies.** 40 requests at once gave it 640, on virtax's simulated cluster. Now it has those of four regions at most.

A reading on 26 December 2026 went for what the head of the library had listed as not seen until then. Ten correct programs were written to run into it. Nine got a wrong answer without a word, or crashed after a merge. So it was no fine print. Programs 62 to 67 keep it so that they do not:

| The program | Right | It said, before |
|---|---|---|
| [A lock made of OpenMP's atomics](../test/holes/62-lock-made-of-atomics.c), under which a vertex joins a set if its neighbour has not | 0 pairs of neighbours | 328 to 568 |
| [The same with a lock of C++'s atomics in each vertex](../test/holes/67-locks-of-cpp.cpp) | 0 pairs | 560 to 792 |
| [Writes to memory that libc allocated for it](../test/holes/63-memory-from-libc.c): by `hsearch`, `tsearch`, `wcsdup`, `realpath`, `open_memstream` | 5999000, and more | 0, and more |
| [Has libc allocate in the loop](../test/holes/64-memory-from-libc-in-the-loop.c), by `wcsdup` and `sscanf` | 211161 | A crash |
| [Asks the kernel in the loop](../test/holes/65-kernel-tells.c), by `clock_getres` and `pthread_sigmask` | 12000 of 12000 | 4089 to 4105 |

- **Two copies can disagree and change no word in common.** Each sees its neighbour's place free and takes its own. Databases know this as write skew. No comparison of what was written finds it, so the loop has to be refused by how it looks at others. OpenMP's locks were refused already. Now its flushes are, and with them each of its atomics that has an order. An atomic without one promises none, so what the merge gives is an outcome that OpenMP allows. A lock of C++'s atomics is met as it is first taken: a copy stops at the first write to each page anyway, and there it can see that this is an atomic which tells what was there before.
- **What libc allocates is merged now,** if it does so for the program and not for libomp or for this library. Which of them called libc is read from the stack.
- **What the kernel tells** goes by way of the stack, or the loop stays at home. This one was in no list: it was found while looking for the others.
- Program 66 has never been wrong. It has a file open during its loop, and guards the second of these.
- **Programs made by chance** show how much that was. [test/chance.sh](../test/chance.sh) makes them out of loops that allocate, sort, sum and print into memory, and runs each on two, three and five copies. Of its first 600 runs, 303 were wrong with the library of the day before. Now 1,600 programs are right in all of their 4,800 runs, and 16,063 of their loops were merged.
- **OpenMP itself is not always right:** a dynamic loop with `lastprivate` gave a wrong last value in 111 of 20,000 loops, with libomp 21 on ARM and without this library. So no program of these has one.
- **It costs something:** a loop that takes and drops C++'s shared pointers stays at home on ARM, where each of their atomics tells what was there before, and so may one that matches regular expressions, for which libc keeps notes in the program's memory.

Later that day a second reading looked for what the first had left. It had 27 more programs, each of them right by the rules of C and OpenMP, and 14 got a wrong answer. The programs made by chance were taught C++, locks of their own and more, and found a mistake that no reading had: with the library of that morning 160 of their first 600 runs are wrong. Programs 68 to 77 keep it so that they are not:

| The program | Right | It said, before |
|---|---|---|
| [Locks of six kinds](../test/holes/68-locks-of-every-kind.c), on the stack of `main`, and in a page that the loop has written to | 32 seats taken, each time | 32 to 60 |
| [Each says that it is there, and then looks for its neighbour](../test/holes/69-fences.c), with a fence in between | 0 pairs in which neither saw the other | 11 to 24 |
| [Works out which iterations of a loop in chunks are its thread's](../test/holes/71-chunks-it-counts-on.c), from the number of threads | 0 wrong | 60 of 64 |
| [Sets the number of threads to one by a call](../test/holes/72-one-thread-by-a-call.c), and goes on from the iteration before | 64 | 5 to 32 |
| [Goes on with a page that the kernel refused to protect](../test/holes/73-memory-calls-that-fail.c) | 64 | 0 |
| [Changes what `gmtime` returned](../test/holes/74-calendar.c) | the year 99 | 70 |
| [Collects in a vector](../test/holes/77-collected-in-a-vector.cpp), by a reduction | 6667 numbers, and their sum | A crash |

- **A breakpoint on every atomic.** A lock of the program's own was met only if its first use was also the first write to a page. Now a copy has a breakpoint in the place of each atomic, each fence and each pause in the program's code, wherever that may write. A loop that comes to one stays at home. So in a copy no such lock can even be taken.
- **For that the library reads machine code,** as a breakpoint in the middle of an instruction would make another one of it. [test/instructions.sh](../test/instructions.sh) holds its reading against that of `objdump`: 62 million instructions of 31 files, LLVM, Clang, OpenBLAS, Python and video codecs among them. Four begin where `objdump` has none. Three are in the return from a signal, in libc, which is not read for a program, and before the fourth `objdump` had taken data for code. A function with something in it that no program has an instruction for may not be called in a copy at all.
- **C++'s shared pointers still pass** on x86-64. The first stop at each place is looked at: if what it changes is how many own an object, the breakpoint goes.
- **After a reduction nothing may change in a copy.** Each thread throws its part of the vector away at the end of the region, and the copy sent it only then. Now its memory is closed once it has its reduction, and the original frees what the fold did not take. A vector, a list, a map or a long text comes through that. One that is changed as it is thrown away stays at home.
- **Programs that others wrote to test an OpenMP.** [test/suites.sh](../test/suites.sh) runs those of LLVM, and those of the OpenMP Validation and Verification suite, alone and on copies: 1,398 runs of 699 programs, with 1,776 loops merged in them, and none differs. The library of that morning gets them right too, so they would have found nothing of this. But they hold it to what ordinary programs do.
- **It costs something.** A loop with an atomic stays at home even if no two copies would touch the same number, and so does a loop in chunks if the program knows how many threads there are. The twelve programs that others wrote lose nothing by it: in four rounds, two before this and two after, between 12,512 and 12,638 of their loops were merged.
- **Not mine:** Clang 21 gets the reduction of an array wrong in a `dynamic` loop at `-O2`, on one thread and without this library. That is [known](https://github.com/llvm/llvm-project/issues/200032). And two programs of the suites abort now and then at an assertion inside libomp, alone as well, one of them in one run of five. The script repeats such a run.

A reading on 29 December 2026 found one more, on ARM only. How a processor rounds is kept by each of its threads and not in memory. A loop that changed that and did not put it back was merged, and the main thread, which should have gone on with it, had it as before: [program 78](../test/holes/78-rounding.c) got another last digit for a third. On x86-64 libomp itself puts it back at the end of each region, so nothing was lost there. Now such a loop stays at home on ARM. The library for x86-64 stayed the same with that, byte for byte. The same day found:

- **More copies than there may be.** The host service takes only so many forks of a machine, but it started a lost copy again as often as it was asked to. A machine that asked 100 times had 102 copies. Now it gets as many as this library asks for at most, which is two for each copy and two more.
- **A false alarm of my own.** `test/chance.sh` could make a loop with `schedule(auto)` and the reduction of an array, which Clang 21 gets wrong as it does in a `dynamic` one: alone, on one thread and without this library. Of the programs that `prove` can come to, 11 were such on ARM. It makes none any more.
- **What is still lost:** what a loop leaves in `errno`, if the main thread reads that after it. Many functions of the math library set it, so a loop that does cannot be refused for it.

After that all of it ran again on ARM. The 158, 156 and 14 checks are right, and so are 2,000 programs made by chance that nobody had run before, in all of their 6,000 runs with 18,541 loops merged, and the 1,398 runs of 699 programs that others test an OpenMP with. At first one of these ended with a bus error. Libomp leaves a file in `/dev/shm` for each process that is killed, and a container has 64 MB there unless it is told otherwise. Once that is full every OpenMP program ends so, without this library too.

**What the original waits for** changed that night. It had given a loop up after 15 minutes, however well the copies got on. So the longer a loop was, and the more it had to gain, the surer it was to be done twice. Now the 15 minutes are those in which no copy gets on. A copy's sign of life says whether it has taken more work since the last. Of a loop that is not dealt out it cannot say that. There the original goes by how long the loop took when it was tried, and waits twice as long. One kind is still given up: a static loop that adds something up, and takes over half a second for one iteration, so that it cannot be tried. [test/patient.c](../test/patient.c) has two loops that take longer than the limit. The library from before does both again at home, and is done after 12 s. This one is after 6 s.

That is in the library for x86-64 as well, so all of it ran once more, on ARM: 158, 156 and 16 checks, 2,000 other programs made by chance in 6,000 runs with 18,428 loops merged, and the 1,398 runs of the 699 programs. All are right. `test/holes/31-timer.c` failed now and then on a busy machine, with the library and without it. It holds one count against another now, and no longer against the clock.

There are now 158 merge runs, 156 of 78 programs, and 16 of what copies die of, or must not, and of loops that take long.

What it still does not see is in the head of [guest/tributary.c](../guest/tributary.c). The most likely to be met is a program whose answer depends on how many threads had something to do: two copies of four threads are eight, and a loop in pieces is more. A sum of floating-point numbers may round differently, as it may from one plain OpenMP run to the next.

## When a server dies

A copy tells the original every 300 ms that it lives. When one falls silent for 3 seconds, the original has another started with the same number, from the same point, on a worker that did not lose it. Nothing in the original has changed while it waits, so the new copy does the very same work, and the first whole answer for a number counts.

- **`./crash.sh`, a worker's power cut in the middle of the work** (23 December 2026, three virtual servers on a Mac, `sysrq b`): the copy there was given up 11.5 s after the call, started again on the other worker 0.4 s later, and XSBench printed the same checksum as without the cut. The original never restarted. [The run](../results/2026-12-23-power-cut/run.txt). It says nothing about speed: that setup runs copies several times slower than a real server. On two servers in Google Cloud the same cut cost 3 s against one server alone: [the fourth test](#fourth-test-the-library-as-it-is-now).
- **`test/lost.sh`, copies of the process:** one killed, both killed, one killed and then its replacement, one frozen, one frozen and back after its replacement began. All end in the right checksum.
- **The original's own server,** with `TRIBUTARY_HEIR=1` (24 December 2026, two virtual servers on a Mac, virtax 0.1.19). [heir-attacks.sh](../heir-attacks.sh) has six attacks, on the real thing; [the records](../results/2026-12-24-its-own-server):

| What happens in the middle of a region | What came of it |
|---|---|
| The power of its server is cut, after 6 of 30 regions | It went on in another machine, merged the other 24, and printed the right sum |
| The same, and then the power of the server it went on on | It went on in a third, on the first server, which was back. The right checksum |
| Its server is cut off for 50 s, with the power on | One new original, the right checksum, and the old machine stopped once it was back |
| Its user pauses it for 40 s | Nothing was made. The same machine ended it |
| Its user stops the machine; the program is killed in it | Nothing was made, and the copies were cleared away |

  Which machine may be made again, and that never two go on, is in `host/heir.test.mjs`: 51 tests with three servers, on virtax's own simulated cluster. The first version passed mine. A reader who had not written it then found eleven faults: two originals could go on, one failed call could lose the program for good, and the old machine could be left to start again. Ten are repaired, and the eleventh, a machine that its user restarts, is in the README. GitHub's slower runners had found another before: services that all acted at once undid each other's work.

  Three things of my own said "ok" or "FAIL" wrongly on the way: a test script that took the wrong exit status, one that did not see that no power had been cut, and a server left with an older version of the host service.

## Thirteenth test: programs that others wrote

Twelve of them, on three servers, 25 December 2026. They have a [page of their own](others.md#on-three-real-servers).

## Fourteenth test: six servers

Written on 25 December 2026, in the afternoon, before its servers were made. "Every server" had never been more than three. Now there are six, with the ninth test's pool, on virtax 0.1.20, and the library has that day's fixes. They are `n2-standard-4`, with 4 processors each and not 8, since Google gives this project 32 in all: that came out as six of the larger kind were asked for, and nothing had run on them. The programs do half as much as on the larger ones, but for the photograph, which is the same.

The rule: every answer is the one that the program gives alone, and each time is held against the fastest that any of the six servers did it alone. On six servers RSBench and XSBench are at least 4 times as fast, miniBUDE, which forks six times, at least 3.5 times, and the photograph, which one server reads and writes, at least 2.3 times. Three servers run by turns with the six. At the end the power of one of the six is cut while they clean the photograph: the same file. What it gives is written here either way.

**Not passed, by one of its parts,** the same afternoon: XSBench was 3.6 times as fast, and the rule asks for 4. [The records](../results/2026-12-25-six-servers), of the library and the service as they are in commit `7be9320`:

| | The fastest of the six alone | Three | Six | |
|---|---|---|---|---|
| RSBench | 83.9 s | 32.1, 32.3 s | 16.8, 17.1 s | 2.6 and **5.0 times** |
| miniBUDE | 142.1 s | 59.1, 59.3 s | 37.7, 38.3 s | 2.4 and **3.8 times** |
| The photograph | 115.1 s | 51.1, 52.6 s | 33.3, 34.5 s | 2.3 and **3.5 times** |
| XSBench | 53.6 s | 22.9, 23.7 s | 14.8, 15.2 s | 2.3 and **3.6 times. Not passed** |
| One of six servers cut | | | 39.7 s | The same file |

- **Every answer was the one that the program gives alone,** and 37 regions were merged in these runs, up to six copies in each.
- **The servers were not alike.** XSBench took 53.6 s on the fastest and 70.4 s on the slowest. The one that the program runs on takes 65.7 s, and against that one six would be 4.4 times as fast, which is what the script's own summary says. The rule counts the fastest.
- **Each further server adds less.** Of what the servers could do together, by their own times, three reach 96 % with RSBench, 91 % with XSBench, 82 % with miniBUDE and 79 % with the photograph. Six reach 89, 67, 64 and 60 %.
- **What XSBench loses more than doubles,** from 2.1 s with three servers to 4.9 s with six, where RSBench loses 1.2 and 1.8 s. Its six copies ended within 40 ms of each other, so none waited for another. The likely reason is the memory that each copy has to bring over: XSBench reads all over some 190 MB, RSBench far less, and all of it comes from the pool on one server, now for five copies at once. I did not measure the pool here, so that is not shown.

## Fifteenth test: virtax 0.1.21, and the host service in steps

Written on 25 December 2026, a quarter to five in the afternoon, before the servers for 0.1.21 were made. It came out at noon that day. It repairs the fault that I had reported, and among others two that this page and the README had named: what a point costs in the pool, and disks that could not be read after a power cut. It also tells in another way how a machine has ended, and how a server comes back, and the takeover goes by both. On the same day the host service was put into steps with names, which should change nothing. That runs on 0.1.20 as this is written, on three servers of the same kind, so that the one can be told from the other.

The rule, on three servers of 4 processors each and on both versions: 20 calls are right; XSBench gives its checksum on two servers and on three; a copy's server dies; the program's own dies in the middle of 40 short regions, at two moments, and twice in a row; and `stopped`, `killed`, `paused`, `network` and `long` are as they should be. On 0.1.21 also: the program's own server dies while it cleans the photograph; XSBench on three takes no more than a tenth longer than on 0.1.20; and on one server `prove.sh machines ./programs.sh`, and 80 forced loops in quick turn.

**On 0.1.20 it passed. On 0.1.21 it failed at its first step. A first mend passed all of it but one loop in 80, and a second passed all of it,** all on the same day. [The records](../results/2026-12-25-virtax-0.1.21) have each of them:

| | 0.1.20 | 0.1.21, at first | The first mend | The second |
|---|---|---|---|---|
| XSBench, one server alone | 61.3 s | 60.7 s | 62.8 s | 60.3 s |
| XSBench on two | 32.4 s | **at home, 161.9 s** | 31.3 s | 33.2 s |
| XSBench on three | 22.7 s | **at home, 93.7 s** | 22.3 s | 23.2 s |
| 20 calls with four copies, one at the median | right, 0.97 s | | right, 0.98 s | right, 1.03 s |
| A copy's server dies | right | | right | right |
| The program's own dies: at two moments of 40 short regions, and twice in a row | right | | right | right |
| `stopped`, `killed`, `paused`, `network`, `long` | right | | right | right |
| The program's own dies as it cleans the photograph | | | the same file | the same file |
| One server: `prove.sh machines ./programs.sh` | | **69 of 71 right** | 71 of 71 right | 73 of 73 right |
| One server: 80 forced loops | | right, 71 s | **right, but one loop took 60 s** | right, 74 s, no copy lost |

- **What broke.** On 0.1.21 a command that `vx machine exec` has started is ended in a copy of its machine, within half a minute. A loop that needs its copies for longer lost them all, had them made again, lost those too, and then ran at home. So no answer was wrong, but the program took up to 2.7 times as long as without Tributary. Short loops mostly did not notice, and a program that is its machine's own command not at all.
- **How it was found.** The kernel's log in a copy said that init had asked the program to end, as its caller was gone. It is so with virtax alone: [a script](../results/2026-12-25-virtax-0.1.21/exec-in-a-copy.sh) starts a `sleep` in a machine and copies that. On 0.1.20 it runs on in the copy, on 0.1.21 it is gone after half a minute. I [reported it](https://github.com/boxd-sh/virtax/issues/2141). It was confirmed within the hour, and is to be repaired in the release after 0.1.21.
- **The first mend.** A program that was started so goes on in a child from its first moment. The process that virtax knows only waits, hands on the signals that it alone gets, and ends as the child does. So a copy can leave the group that virtax ends. It has to be at the start, as Clang's OpenMP cannot begin anew in a child on a virtax machine: that was my first attempt.
- **What that missed.** A copy left the group once it knew that it was one, a tenth of a second or so after it woke. If virtax's half minute was over in just that moment, all copies of that loop were ended, and those made in their place too, as they are made from the same point. That was one loop of the 80, and later one of 400. It can be had at will: beside something that [writes all the while](../results/2026-12-25-virtax-0.1.21/writes-all-the-while.txt) virtax learns at once that nobody listens in the copy, and then two loops of two lost all their copies. virtax says that this was so before 0.1.21 as well.
- **The second mend.** The program is out of the group as its machine is copied, and back in it, in the original, once the copies are made. Beside the same writer 40 of 40 loops kept all their copies, and without it 400 of 400. The same goes for a program that a shell began, and `programs.sh` now does five loops of each beside a writer. A loop of 40 s, typed into a shell with a terminal, [kept its copies as well](../results/2026-12-25-virtax-0.1.21/begun-in-four-ways.txt); with the first mend it lost six and took 215 s. `test/lost.sh` has eight checks of both mends: how the program ends, by itself and by a crash; a signal to the first process alone and one to all; the first one killed; and what happens if virtax ends all of it in the original just as its machine is being copied.

## Sixteenth test: the blind spots closed

Written on 26 December 2026, in the night, before its servers were made. The library now merges what libc allocates for the program, and refuses more than before ([why](#never-a-wrong-answer-without-a-word)). Part of that goes by single instructions of x86-64, and so far it has run on ARM only.

The rule, on virtax 0.1.21. On one server: `merge.sh`, `holes.sh` and `lost.sh` pass on x86-64, and so do the twelve programs that others wrote, with as many merges as before; `prove.sh machines ./programs.sh`; and 80 forced loops in quick turn. On three servers of 4 processors each: 20 calls are right; XSBench takes no more than a tenth longer than in the fifteenth test, on two and on three; a copy's server dies; the program's own dies in the middle of 40 short regions, twice in a row, and while it cleans the photograph; and `stopped`, `killed`, `paused`, `network` and `long` are as they should be. What it gives is written here either way.

**Passed, all of it,** the same night. [The records](../results/2026-12-26-blind-spots):

| | The fifteenth test | Now |
|---|---|---|
| XSBench, one server alone | 60.3 s | 61.6 s |
| XSBench on two | 33.2 s | 34.1 s |
| XSBench on three | 23.2 s | 23.8 s |
| 20 calls with four copies, one at the median | right, 1.03 s | right, 1.00 s |
| A copy's server dies | right | right |
| The program's own dies: at two moments of 40 short regions, and twice in a row | right | right |
| The program's own dies as it cleans the photograph | the same file | the same file |
| `stopped`, `killed`, `paused`, `network`, `long` | right | right |
| One server: `prove.sh machines ./programs.sh` | 73 of 73 right | 73 of 73 right |
| One server: 80 forced loops | right, 74 s | right, 72 s |
| `merge.sh`, `holes.sh` and `lost.sh` on x86-64 | | 150, 134 and 14 right |
| The twelve programs that others wrote, with every loop forced | right, 12,512 loops merged | right, 12,635 merged |

All this ran at commit `6a1ad9b`. After it only the linking of the library changed: it had come to need `libgcc_s`, which the image of a C program may not have. With that mended (`994a8b3`) the local suites and `prove.sh` ran once more, and these are the figures of that run.

## Seventeenth test: the film again, with the library as it is now

Written on 26 December 2026, in the morning, before its servers were made. The film, and the times on six servers, are from the day before the blind spots were closed. The library does more at each loop since then, and only three servers have seen that so far.

The rule, on six servers as in the [fourteenth test](#fourteenth-test-six-servers): every answer is the one that the program gives alone, and each time is held against the fastest that any of the six did it alone. RSBench, miniBUDE, XSBench and the photograph keep at least nine tenths of what they gained there, which was 5.0, 3.8, 3.6 and 3.5 times. Then the eight takes of the film once more: alone, on six, a helper's server made to reboot at three moments, and the program's own at three. The file is the same each time. With a helper gone it takes at most half as long as the fastest server alone, and with the program's own server gone it is still sooner than that server. At the end two servers go in a row. What it gives is written here either way.

**Passed, all of it,** the same morning, with the library as it was at commit `f9cdfe9`. [The records](../results/2026-12-26-six-servers-again):

| | The fastest of the six alone | Six | | In the fourteenth test |
|---|---|---|---|---|
| RSBench | 87.0 s | 17.1, 17.5 s | **5.1 times** | 5.0 times |
| miniBUDE | 144.6 s | 37.1, 38.4 s | **3.9 times** | 3.8 times |
| XSBench | 58.6 s | 14.3, 14.4 s | **4.1 times** | 3.6 times |
| The photograph | 118.0 s | 33.3 s | **3.5 times** | 3.5 times |
| It, with a helper's server made to reboot at three moments | | 37.4, 42.9, 47.7 s | The same file | |
| It, with the program's own server made to | | 75.7, 78.3, 79.5 s | The same file | |
| Two servers in a row, each time the program's own | | | The right checksum, on a third | |

Hours later that library was found wrong in [a few more ways](#never-a-wrong-answer-without-a-word), none of which these programs meet. So all of it is done once more.

## Eighteenth test: a breakpoint on each atomic

Written on 26 December 2026, at noon, before its servers were made. In a copy there is now a breakpoint on each atomic of the program, a copy's memory is closed after a reduction, and more. On x86-64 all that has run with processes in the place of machines only.

The rule, on virtax 0.1.21. On one server: `prove.sh machines ./programs.sh`, 80 forced loops in quick turn, and, for the first time on real machines, 30 programs made by chance with every loop forced. Each prints what it prints alone. On six servers: all of the seventeenth test, with the same to keep. What it gives is written here either way.

**The first part passed,** at commit `89baecd`. [The records](../results/2026-12-26-eighteenth-test):

| On one server | The sixteenth test | Now |
|---|---|---|
| `prove.sh machines ./programs.sh` | 73 of 73 right | 73 of 73 right |
| 80 forced loops | right, 72 s | right, 66 s |
| 30 programs made by chance, on copies of a real machine | | right, 108 loops merged |
| With processes for machines: `merge.sh`, `holes.sh` and `lost.sh` | 150, 134 and 14 right | 150, 154 and 14 right |
| The twelve programs that others wrote, with every loop forced | right, 12,635 loops merged | right, 12,638 merged |
| 2,000 programs made by chance, on two, three and five copies | | 6,000 of 6,000 runs right, 19,530 loops merged |
| 2,000 more, on ARM, after they had learnt a few more kinds of loops | | 6,000 of 6,000 runs right, 18,382 loops merged |

**So did the second,** by its rule, the same afternoon:

| | The fastest of the six alone | Six | | In the fourteenth test |
|---|---|---|---|---|
| RSBench | 85.0 s | 16.9, 17.3 s | 5.0 times | 5.0 times |
| miniBUDE | 142.9 s | 37.3, 38.1 s | 3.8 times | 3.8 times |
| XSBench | 56.2 s | 14.4, 14.5 s | 3.9 times | 3.6 times |
| The photograph | 117.3 s | 33.6 s | 3.5 times | 3.5 times |
| It, with a helper's server made to reboot at three moments | | 52.3, 53.9, 54.9 s | The same file | |
| It, with the program's own server made to | | 76.2, 86.1, 91.5 s | The same file | |
| Two servers in a row, each time the program's own | | | The right checksum, on a third | |

**But something had been lost on the way, and no test had an eye on it.** With a helper's server gone the photograph took 52 to 55 s, where it had been 37 to 48 s in the morning. Its loop was no longer dealt out in pieces: each copy had a sixth of it from the start, and the one that took a lost one's place had to do all of that again. G'MIC looks whether `OMP_NUM_THREADS` is set, and since that day the library took whoever reads it for a program that knows how many threads there are. Now that counts only for loops in chunks, where the number gives something away. In [test/pieces.c](../test/pieces.c) a loop counts its own pieces. With the library of this test it fails.

## Nineteenth test: the library as it is handed in

Written on 26 December 2026, in the afternoon, before its six servers were made, and while its single ones were starting. The rule is that of the eighteenth, both parts of it. And the photograph's loop is dealt out in at least 40 pieces again, and with a helper's server gone it takes no more than 50 s. What it gives is written here either way.

**The first part passed,** at commit `1916914`. [The records](../results/2026-12-26-as-handed-in):

| On one server | The eighteenth test | Now |
|---|---|---|
| `prove.sh machines ./programs.sh` | 73 of 73 right | 73 of 73 right |
| 80 forced loops | right, 66 s | right, 76 s |
| 30 programs made by chance, on copies of a real machine | right, 108 loops merged | right, 102 merged |
| With processes for machines: `merge.sh`, `holes.sh` and `lost.sh` | 150, 154 and 14 right | 158, 154 and 14 right |
| The twelve programs that others wrote, with every loop forced | right, 12,638 loops merged | right, 12,553 merged |
| 2,000 programs made by chance, on x86-64 | 6,000 of 6,000 runs right, 19,530 loops merged | 6,000 of 6,000 right, 18,963 merged |
| The same, on ARM | 6,000 of 6,000 runs right, 18,382 loops merged | 6,000 of 6,000 right, 18,370 merged |
| 699 programs that LLVM and the OpenMP validation suite test with | 1,398 runs as alone | 1,398 runs as alone |

The programs made by chance learnt a few more kinds of loops in between, so those of x86-64 are not all the same in the two columns.

**And so did the second:**

| | The fastest of the six alone | Six | | In the fourteenth test |
|---|---|---|---|---|
| RSBench | 86.0 s | 17.1, 17.5 s | **5.0 times** | 5.0 times |
| miniBUDE | 144.2 s | 37.2, 38.1 s | **3.9 times** | 3.8 times |
| XSBench | 58.0 s | 14.5, 14.5 s | **4.0 times** | 3.6 times |
| The photograph | 117.4 s | 33.4 s | **3.5 times** | 3.5 times |
| It, with a helper's server made to reboot at three moments | | 37.5, 44.9, 49.2 s | The same file | |
| It, with the program's own server made to | | 77.5, 83.1, 81.1 s | The same file | |
| Two servers in a row, each time the program's own | | | The right checksum, on a third | |

The photograph's loop is dealt out in 44 pieces again, and in 45 to 47 when a server goes. In [the first of these takes](../results/2026-12-26-as-handed-in/six-servers/film-cut-1-pieces.txt) copy 1 had been given 20 iterations from 133 on as its server went. The one made in its place was given the same 20.

## Twentieth test: virtax 0.1.26

Run on 29 December 2026 on GitHub's runners, each of them one server. Five releases had come out since 0.1.21. The rule was not written down before the first run: what passes on 0.1.21 has to pass. The scripts install 0.1.26 now. `programs.sh` no longer sets `KMP_AFFINITY=disabled`, which libomp needed until virtax 0.1.23.

**Passed, all of it,** once with that setting and once without:

| On one server | 0.1.21 | 0.1.26 |
|---|---|---|
| XSBench, smallpt and G'MIC on copies, loops beside a writer, a program ended in the middle | right | right |
| 80 forced loops in quick turn, and 100 left to themselves | right | right |
| 20 calls with four copies, on Ubuntu 24.04 and on 26.04 | right | right |
| All four copies back, at the median of each run | 0.46 to 0.64 s in eight runs | 0.67 to 0.89 s in four |

- **A call takes longer.** On processors of the same name four copies are back 0.1 to 0.3 s later than on 0.1.21. The first write to each page after a point costs more on 0.1.26 ([the twelfth note](virtax-notes.md)), so the original stores what they send more slowly. To a loop of some seconds it makes no difference.
- **Not run in this test:** anything on several servers. That is the [next one](#twenty-first-test-six-servers-on-virtax-0126). The takeover has only its 51 tests on the cluster that virtax's SDK simulates, and they pass with that of 0.1.26.

## Twenty-first test: six servers on virtax 0.1.26

Written on 29 December 2026, late in the evening, before its servers were made. The scripts install 0.1.26 since today, and only single servers have seen it. A fork takes a little longer there, and virtax now ends machines and brings servers back in another way. The library waits for its copies in another way too, and every script that this test runs has been laid out anew.

The rule, on six servers as in the [nineteenth test](#nineteenth-test-the-library-as-it-is-handed-in): every answer is the one that the program gives alone, and each time is held against the fastest that any of the six did it alone. RSBench, miniBUDE, XSBench and the photograph keep at least nine tenths of what they gained there, which was 5.0, 3.9, 4.0 and 3.5 times. The photograph's loop is dealt out in at least 40 pieces. Then the eight takes of the film: alone, on six, a helper's server made to reboot at three moments, and the program's own at three. The file is the same each time. With a helper's server gone it takes no more than 50 s, and with the program's own gone it is still sooner than the fastest server alone. Two servers go in a row. And `regions`, `stopped`, `killed`, `paused`, `network` and `long` of `heir-attacks.sh` are as they should be. What it gives is written here either way.

**Not passed at first.** It ran the same evening, on six `n2-standard-4` and one more for the pool. [The records](../results/2026-12-29-virtax-0.1.26/six-servers/first-round): XSBench and the photograph, the program's own server gone at three moments, two servers in a row and the six attacks were as they should be. RSBench and miniBUDE gave the right answers and gained nothing: 88.7 and 145.6 s on six servers, since every loop stayed at home. And five of the film's eight takes had no machine to run in.

Both had one reason. Since 0.1.25 a worker promises no more memory than it has, where it was twice that. Machines of 4 GB that earlier scripts had left behind, and the memory of their points, took up 14.5 of the 15.6 GiB of the program's own server. So it had no room for the copy that stays beside the program. Tributary gave the whole fork up when one copy was refused. That copy goes to another worker now, and the scripts take their machines away when they end. A host test holds the first, and fails without the change.

**Then it passed, all of it,** within the next hour, on the same servers and with the library unchanged: all of it once more, but for the times of each server alone. Those are from the start of the evening, and the same server was the fastest each time. [The records](../results/2026-12-29-virtax-0.1.26/six-servers).

| | The fastest of the six alone | Six | | In the nineteenth test |
|---|---|---|---|---|
| RSBench | 82.4 s | 16.8, 17.3 s | **4.9 times** | 5.0 times |
| It, with the program's own server full | | 19.5, 19.9 s | **4.2 times** | not tried |
| miniBUDE | 139.9 s | 36.2, 36.6 s | **3.9 times** | 3.9 times |
| XSBench | 55.9 s | 13.7, 14.1 s | **4.1 times** | 4.0 times |
| The photograph | 112.2 s | 32.2, 33.1 s | **3.5 times** | 3.5 times |
| It, with a helper's server made to reboot at three moments | | 35.8, 37.4, 47.6 s | The same file | |
| It, with the program's own server made to | | 66.9, 80.0, 73.3 s | The same file | |
| Two servers in a row, each time the program's own | | | The right checksum, on a third | |

- **The full server** is new, and not in the rule: two idle machines of 4 GB beside the program, which is what had stopped it. Both times its copy went to another server, which then did two shares.
- **One take showed nothing, so I filmed it again.** When the second one with a helper's server began, virtax still counted that server as dead from the reboot before, so no copy was on it when its power went again. It gave the same file after 36.7 s. The 37.4 s in the table are of the take after that, in which a copy was lost.
- **Alone on the program's own server:** `each.sh`, which times that, found no room there either. The runs that six servers are held against have it: 87.3 s for RSBench, 141.2 s for miniBUDE, 59.5 s for XSBench and 115.9 s for the photograph, at its fastest. So it is never the fastest of the six.
- The photograph's loop is dealt out in 44 pieces, and in 45 to 47 when a copy is lost.
- What 0.1.26 makes slower at each point ([the twelfth note](virtax-notes.md)) does not show here. The photograph's 25,000 changed pages are stored in 0.9 to 1.1 s, as on 0.1.21.

## Twenty-second test: virtax 0.1.28

Written on 31 December 2026, with its runs under way and none of them at an end. 0.1.28 takes back what 0.1.26 made slower. It also ends two faults by which a machine could get another machine's memory once its host had restarted: one in every release up to 0.1.26, one in 0.1.27.

The rule: the 69 host tests pass with the SDK of 0.1.28. On GitHub's runners `test` and `prove` are right in all that they were right in on 0.1.26. And on a server that was upgraded from 0.1.25, writing 64 MiB right after a point takes no more than 1.2 times as long as it took there. How soon four copies are back is written down too, without a rule, since it depends on the processor that a run gets.

**Passed, all of it,** within the hour. The scripts install 0.1.28 now.

| On one server | 0.1.26 | 0.1.28 |
|---|---|---|
| The 69 host tests, with virtax's own simulated cluster | pass | pass |
| XSBench, smallpt and G'MIC on copies, loops beside a writer, a program ended in the middle | right | right |
| 80 forced loops in quick turn, and 100 left to themselves | right | right |
| 20 calls with four copies, on Ubuntu 24.04 and on 26.04 | right | right |
| 64 MiB written right after a point, against 0.1.25 on the same server, on eight of them | 1.8 to 12 times as long | 1.03 times at most |
| All four copies back, at the median of each run | 0.67 to 0.89 s in four runs | 0.59 and 0.62 s in two |

- 0.1.27 is as slow at that write as 0.1.26. [The times of each server](../results/2026-12-31-virtax-0.1.28/first-write.txt).
- **Not run in this test:** anything on several servers. That is the [next one](#twenty-third-test-six-servers-on-virtax-0128).

## Twenty-third test: six servers on virtax 0.1.28

Written on 31 December 2026, in the morning, before its servers were made. The scripts install 0.1.28 since last night, and only single servers have seen it. So it was with 0.1.26, until six servers showed what the single ones had not. And 0.1.27 and 0.1.28 changed what becomes of a machine's memory when its server restarts, which the takeover rests on.

The rule is that of the [twenty-first test](#twenty-first-test-six-servers-on-virtax-0126), to be met in the first round, and three things more. Each of the six servers is timed alone, the program's own as well. In each of the three takes in which a helper's server goes, a copy is lost with it: a take waits until every server is back and nothing is left of the take before. And with the program's own server filled up by two idle machines of 4 GB, no copy is put there, and RSBench is still at least 3.8 times as fast. What it gives is written here either way.

**Passed, all of it, in the first round,** the same morning, at commit `8c8005f`. [The records](../results/2026-12-31-virtax-0.1.28/six-servers):

| | The fastest of the six alone | Six | | In the twenty-first test |
|---|---|---|---|---|
| RSBench | 86.1 s | 17.1, 17.8 s | **5.0 times** | 4.9 times |
| It, with the program's own server full | | 20.3, 21.5 s | **4.2 times** | 4.2 times |
| miniBUDE | 140.9 s | 36.3, 36.6 s | **3.9 times** | 3.9 times |
| XSBench | 58.4 s | 14.1, 14.8 s | **4.1 times** | 4.1 times |
| The photograph | 113.3 s | 31.6, 33.7 s | **3.6 times** | 3.5 times |
| It, with a helper's server made to reboot at three moments | | 35.9, 42.4, 47.5 s | The same file, with a copy lost each time | |
| It, with the program's own server made to | | 74.9, 81.9, 71.4 s | The same file | |
| Two servers in a row, each time the program's own | | | The right checksum, on a third | |

- No fork was refused, and none failed, on any of the six servers.
- **The program's own server was the fastest of the six for XSBench.** The twenty-first test could not time it with the others.
- The photograph's loop is dealt out in 44 pieces, and in 45 to 47 when a copy is lost.
- Writing 64 MiB right after a point takes 0.64 s on these servers. On 0.1.26 it took 1.03 s.
- **Why a take of the twenty-first test lost no copy** was a fault of my script. For some 30 s after its power went, virtax still counts a server as alive. The next take began in that time, and a copy of the last one, still on the list, set off its power cut. A take now waits 45 s, and until the list is empty.

## What a point costs

`./capture-cost.sh`, on GitHub's runners, 23 December 2026: random reads of 256 MiB. The first pass after a point takes 0.6 s longer in the original, and 1.7 to 1.9 s longer in a copy, as each page is touched again. After that the original reads 4 to 5 % slower than before, at the median.

## A program that people use

[G'MIC](https://gmic.eu) 4.1.2 is an image processor of some 90,000 lines of C++, and what works behind plug-ins for GIMP and Krita. [test/gmic.sh](../test/gmic.sh) builds it from its own sources, at a fixed commit and unchanged. `programs.sh` has it take the noise out of a picture, alone and then on two copies of its machine, on a one-server virtax at GitHub, 24 December 2026:

- the two files are the same, byte for byte;
- it comes to five loops, all different. Each got a fork then and was merged, though four took less than 0.6 s of work: since the eighth test those stay at home. The one that compares each patch of the picture with those around it is where the time goes.

How fast it is on several servers is in the [seventh](#seventh-test-a-photograph), the [eighth](#eighth-test-the-photograph-again) and the [ninth test](#ninth-test-the-same-after-the-fixes).

One thing had to change in the library for it. Each thread makes itself some memory before the loop, and that was taken for a write outside the loops. It is none, as long as no other thread is told where that memory is: program 52 tells, and runs at home.

## Many loops in quick turn

`./loops.sh`, on 24 December 2026: a program of 100 loops, each of under a millisecond, one right after the other, on a one-server virtax at GitHub. No run before had forked a machine more than 20 times.

- **It stood still after 62 loops.** Each fork leaves the machine a layer of memory, 64 is virtax's limit, and it merges them only while no point and no copy has them too. Tributary always started a fork while the last one's copies were still being cleared. Then each loop waited for its time limit, 60 s here and 900 s unless told otherwise, and ran at home.
- **Now a fork waits, once in eight, until nothing is left of the earlier ones.** With that all 100 were merged, but the last ones took up to 11.5 s: virtax also keeps 64 MiB of the pool for each point of a machine, for as long as the machine is there ([its issue 1936](https://github.com/boxd-sh/virtax/issues/1936)), and the test's 16 GiB were running out. So a machine is forked 500 times at most.
- **Above all, such a loop should not be forked.** A fork took a second for less than a millisecond of work. The copies say how long they worked, so after its first fork the library knows whether it paid. If not, the loop runs at home, is timed there, and gets another once that would pay. (Since the eighth test such a loop does not get even the one.)

| | Loops | Forks | Time | |
|---|---|---|---|---|
| Left to itself, two runs | 100 | 1 | 2 and 3 s | The right answer. Passed |
| Told to fork each time, with an 18 GiB pool, two runs | 80 | 80 | 98 and 108 s, the slowest 2.7 s | The right answer, none at home. Passed |

## Who does how much

A loop with a `dynamic` or a `guided` schedule is dealt out by the original: a quarter of what is left at a time, for two copies, and less towards the end. What each number was given is kept, so a copy that takes a lost one's place is given the same again.

Two copies of a process, with two threads each, run 800 iterations that sleep for a fixed time, so no processor's speed is in it. Two runs each, on 23 December 2026:

| | Halves, as before | Dealt out | Shared perfectly |
|---|---|---|---|
| All iterations alike | 2.13, 2.11 s | 2.13, 2.11 s | 2.0 s |
| One copy stands still for 1 s | 3.12, 3.11 s | 2.63, 2.61 s | 2.5 s |
| The second half takes four times as long | 3.30, 3.29 s | 2.11, 2.09 s | 2.0 s |
