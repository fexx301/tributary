# Tributary

**Fork a running program across every server. Get one program back.**

In work for the virtax holiday hackathon, since 23 December 2026. Results appear here only when a file in `results/` shows them.

## First test: can a program fork its own machine?

A C program inside a [virtax](https://virtax.dev) machine calls `machine_fork(4)`. A host service learns who is calling from the worker, captures the machine, and starts four machines from the point. The call returns in all four, each with its own number, and in the original.

The pass rule, written before the first run:

- 20 calls in a row, by one machine, and every one of them complete;
- in each, four different machines return from the call, numbered 0 to 3;
- each still holds the random value the program put on its heap just before the call, and never sent anywhere;
- the original returns from the call as well, and is never restarted;
- all four are back within 2 seconds of the call.

**Passed on 23 December 2026**, on virtax 0.1.19, on two of GitHub's runners (2 processors, machines nested in a virtual server). [The records](results/2026-12-23-one-server).

| | Ubuntu 24.04 | Ubuntu 26.04 |
|---|---|---|
| Calls complete and right | 20 of 20 | 20 of 20 |
| All four copies back: median | 0.71 s | 0.77 s |
| All four copies back: slowest | 2.00 s | 1.16 s |

- The slowest call sits on the limit. Calls 0, 8 and 15 are slow on both runners, and all of that is the wait for the point to be ready. We have not found out why.
- After 20 calls, with every copy, point and disk removed, 2.4 to 3.0 GiB of the pool stays in use, and still does 20 s later. An earlier run with a 4 GiB pool ran out after 8 and 15 calls.
- One server, so this says nothing about speed, or about a copy on another server.

`./test.sh` installs virtax on an empty Ubuntu server (use one you can wipe) and runs it. GitHub runs it on its own runners on each push.
