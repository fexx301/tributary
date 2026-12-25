# Twelve programs that others wrote

XSBench, smallpt and G'MIC are what Tributary was built with, so they say little about the next program. This page is about twelve more. The list was written down on 25 December 2026, before they were run, and none is taken off it for what comes out.

They are programs for Linux with OpenMP in C or C++, that can be had freely, are known in their field, and need no other library than libomp: seven small stand-ins for scientific codes, two benchmarks, and three programs that people use or read for themselves.

| Program | What it does | From |
|---|---|---|
| [RSBench](https://github.com/ANL-CESAR/RSBench) | How neutrons meet matter, by another way than XSBench | Argonne |
| [miniBUDE](https://github.com/UoB-HPC/miniBUDE) | Docks a molecule to a protein | Bristol |
| [lavaMD](https://github.com/yuhc/gpu-rodinia) | Particles in boxes, from the Rodinia suite | Virginia |
| [srad](https://github.com/yuhc/gpu-rodinia) | Takes the speckle out of an ultrasound picture, from Rodinia | Virginia |
| [CoMD](https://github.com/ECP-copa/CoMD) | Atoms of a metal | Los Alamos and others |
| [LULESH](https://github.com/LLNL/LULESH) | A shock wave in a gas | Livermore |
| [HPCG](https://github.com/HPCG-benchmark/hpcg) | Conjugate gradients, the other list of the TOP500 | Sandia, Tennessee |
| [STREAM](https://github.com/jeffhammond/STREAM) | How fast memory is | Virginia |
| [NPB EP](https://github.com/GMAP/NPB-CPP) | Random numbers in pairs, from the NAS benchmarks in C++ | PUCRS, after NASA |
| [FastTree](https://github.com/morgannprice/fasttree) | Family trees of genes | Berkeley |
| [tinyraytracer](https://github.com/ssloy/tinyraytracer) | A ray tracer in 256 lines, for learning | |
| [llama2.c](https://github.com/karpathy/llama2.c) | Runs a small language model | |

**Known before:** RSBench, lavaMD, srad, CoMD and LULESH had been tried the night before, with small problems and processes for copies. The first, second and fourth were shared out in part or whole, the others stayed at home, and no answer was wrong. miniBUDE had not been built. The other six had not been run.

**The rule.** Each is built with Clang from a fixed version, without a change to its sources, and run alone and then with the library, which is told nothing about it. Its output has to be the same, but for times and what is made from them. Where it sums floating-point numbers, it has to be what the program gives alone with as many threads as all copies have together. A program that stays at home is no failure, and its reason is given. One that gets another answer, crashes, or takes much longer than alone, is, and is written here with what became of it.

## What came out

**All twelve are right,** on 25 December 2026, with two copies and with three. Processes stood in for machines here, on one virtual server of a Mac: this is about answers, not speed. [test/others.sh](../test/others.sh) fetches and builds them, [test/others-check.sh](../test/others-check.sh) runs them, and [the records](../results/2026-12-25-programs-of-others) have every line.

Each ran twice over: left to itself, where a loop is shared out only if that pays, and with **every loop forced**, however short, which is the harder test. In that one, 12,512 loops were shared out and merged, and no answer was wrong.

| Program | Left to itself, with a problem of about a second | With every loop forced, two copies |
|---|---|---|
| RSBench | Its one loop is shared out | The same |
| lavaMD | Its one loop is shared out | The same |
| miniBUDE | Shared out once. After that it is too short here | 7 loops merged |
| CoMD | One loop shared out, the others too short | 133 merged |
| tinyraytracer | Shared out once. After that it is too short here | The same |
| STREAM | Some shared out, and then no more: it writes as much as it works | 82 merged |
| srad | Stays: each loop takes under a millisecond | 120 merged |
| LULESH | Stays: loops of microseconds, and some ask which thread they are on | 2,520 merged |
| HPCG | Stays: the same, and some wait for each other | 2,748 merged |
| llama2.c | Stays: loops of microseconds | 103 merged. In 142 two copies changed neighbouring numbers, so it did them at home |
| NPB EP | **Stays, though it is just the kind that would gain:** its threads wait for each other, and [the library does not follow that](#why-nine-stay-at-home) | None |
| FastTree | Stays: loops of 1.5 ms, most with a barrier in them, which copies cannot keep | 499 merged, 3,833 done at home, the same tree |

- **So seven of the twelve gain nothing** (from STREAM down), and on [real servers](#on-three-real-servers), where a fork costs more, nine, and EP is the one to be sorry for.
- **What is compared** is what a program computes: checksums, energies, pictures, a tree, a text. HPCG goes by the clock as to how often it solves its problem, so it is held to what it solved: the residual, and how fast it got there.
- **Some do not give the same twice, alone.** The last digit of EP's sum changes from run to run, and CoMD's eleventh with the number of threads. There the answer has to be one that the program gives alone, with as many threads as one copy has or as all have together.
- **lavaMD makes its input from the second it is started in,** so no two runs of it are alike. Time is held still for it, alone and with the library ([test/clock.c](../test/clock.c)); its source is as it was.
- **The rule did not say that** before the run, and the first version of the check called EP and HPCG wrong for it, though both had stayed at home. It also stopped LULESH and llama2.c after a minute. They have smaller problems now when every loop is forced. It missed three things too, which came out as the speeds were prepared: lavaMD had only matched when both runs began in the same second, HPCG's residual was not looked at, and a program that failed alone as well would have passed. The records are from after that was put right.
- **Time, forced:** many times longer than alone, some 700 times for LULESH. Nobody should run it so: it is there to find wrong answers.

## On three real servers

On 25 December 2026, three `n2-standard-8` servers of Google Cloud and virtax 0.1.20, by [others-speed.sh](../others-speed.sh), with problems of a minute or two where the program lets one choose. The time is the whole program's, from its start to its end, held against the fastest that any of the three servers did it alone. All answers were the same as alone, in all 35 runs with copies.

| | The fastest server alone | Two | Three | |
|---|---|---|---|---|
| **RSBench**, 80 million lookups | 84.5 s | 45.6, 45.9 s | 30.4, 30.6 s | 1.9 and **2.8 times** |
| **miniBUDE**, its larger molecule, 6,144 poses | 147.4 s | 81.0, 81.3 s | 54.1, 55.6 s | 1.8 and **2.7 times**, six loops, six forks |
| **lavaMD**, 64,000 boxes | 64.7 s | 49.5, 49.7 s | 42.6, 43.6 s | 1.3 and **1.5 times** |

- **lavaMD** does its loop in 45.8 s alone and in 22.1 s on three, 2.1 times as fast. Then it writes 256 MB of text with one thread, and no server can help it with that.
- **The other nine stayed at home,** with the right answer: srad, CoMD (two million atoms), LULESH, HPCG, STREAM, EP, FastTree, tinyraytracer and llama2.c. Those that take seconds took as long as alone, give or take what a rented server varies by. tinyraytracer went from 0.14 s to 0.23 s: that is what looking costs.
- **EP seemed to be twice as fast at home, which cannot be.** Its one run alone had taken 20.8 s. In 26 more it took 8.8 to 10.1 s, alone and with the library. So a single run says little here, and the nine have only one each, but for EP and tinyraytracer.
- **The server that the program starts on was the slowest of the three,** by 9 % for RSBench. Against that one it would be 3.0 times.

## Why nine stay at home

A fork costs a second or more, and up to 6 s for a program that holds much memory. So we measured, on 25 December 2026, how long the loops of these nine take each time the program comes to them: with 4 processors and at the sizes of the three servers' test ([the record](../results/2026-12-25-programs-of-others/regions.txt), made with [test/odd/regions.c](../test/odd/regions.c)).

| | Of its time in parallel regions | Its main one takes, each time |
|---|---|---|
| llama2.c | 93 % | 0.07 ms |
| srad | 80 % | 1.5 ms |
| FastTree | 50 % | 1.6 ms |
| HPCG | 16 % | 2.4 ms |
| STREAM | 96 % | 19 ms |
| LULESH | 80 % | 88 ms |
| tinyraytracer | 83 % | 0.18 s, and it comes once |
| CoMD, two million atoms | 93 % | 2.0 s |
| **EP** | 100 % | **20 s, and it comes once** |

- **Eight would gain nothing if the library could follow all that they do.** CoMD comes nearest, but its atoms move from one step to the next, and all copies would need them each time.
- **EP is the one that is lost to us.** In its one region threads wait for each other at a barrier and at a sum, take turns in a critical section, and ask for their numbers. The library follows none of these.
