// How fast is a machine before and after a point is taken of it? ms for arithmetic alone, for random reads of 256 MiB, and
// for one write to each of 4,096 pages not written since the last round and to 4,096 new ones: us for each page.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#define WORDS (32ul << 20)
enum { PAGES = 4096 };
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }
static uint64_t *m, sink;
static double arithmetic(void) { double t = now(); uint64_t x = 1; for (long i = 0; i < 300000000; i++) x = x * 6364136223846793005u + 1; sink += x; return now() - t; }
static double reads(void) { double t = now(); uint64_t x = 1; for (long i = 0; i < 6000000; i++) x = m[(x * 0x9e3779b97f4a7c15u >> 20) % WORDS] + i; sink += x; return now() - t; }
static double writes(char *at) { double t = now(); for (int i = 0; i < PAGES; i++) at[i * 4096ul]++; return (now() - t) * 1e3 / PAGES; }
int main(void) {
	setvbuf(stdout, NULL, _IONBF, 0);
	m = malloc(WORDS * 8);
	for (size_t i = 0; i < WORDS; i++) m[i] = i * 0x9e3779b97f4a7c15u;
	for (int round = 0; round < 400; round++) {
		char *old = (char *)m + (round % 14) * (PAGES * 4096ul), *new = malloc(PAGES * 4096ul);
		double w1 = writes(old), w2 = writes(old), n1 = writes(new), n2 = writes(new), a = arithmetic(), r1 = reads(), r2 = reads();
		free(new);
		printf("%d arithmetic %.0f ms, reads %.0f %.0f ms, us a page written: old %.1f again %.1f, new %.1f again %.1f\n", round, a, r1, r2, w1, w2, n1, n2);
		sleep(1);
	}
	return sink == 42;
}
