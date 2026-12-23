// How fast is a machine before and after a point is taken of it? Prints ms for arithmetic alone, for random reads of
// 256 MiB, and for the same once every page has been written again.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#define WORDS (32ul << 20)
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }
static uint64_t *m, sink;
static double arithmetic(void) { double t = now(); uint64_t x = 1; for (long i = 0; i < 300000000; i++) x = x * 6364136223846793005u + 1; sink += x; return now() - t; }
static double reads(void) { double t = now(); uint64_t x = 1; for (long i = 0; i < 6000000; i++) x = m[(x * 0x9e3779b97f4a7c15u >> 20) % WORDS] + i; sink += x; return now() - t; }
int main(void) {
	setvbuf(stdout, NULL, _IONBF, 0);
	m = malloc(WORDS * 8);
	for (size_t i = 0; i < WORDS; i++) m[i] = i * 0x9e3779b97f4a7c15u;
	for (int round = 0; round < 400; round++) {
		double a = arithmetic(), r1 = reads(), r2 = reads(), r3 = -1;
		if (!access("/again", F_OK)) { unlink("/again"); for (size_t i = 0; i < WORDS; i += 512) m[i] ^= 1; r3 = reads(); }
		printf("%d arithmetic %.0f reads %.0f %.0f rewritten %.0f\n", round, a, r1, r2, r3);
		sleep(1);
	}
	return sink == 42;
}
