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

`./test.sh` installs virtax on an empty Ubuntu server (use one you can wipe) and runs it. GitHub runs it on its own runners on each push.
