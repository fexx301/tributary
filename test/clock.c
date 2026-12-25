// Holds time() still, for lavaMD: it makes its input from the second it is started in, so no two runs of it are alike otherwise. Loaded before it, alone and with the library.
long time(long *t) { if (t) *t = 1; return 1; }
