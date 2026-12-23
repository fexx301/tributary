// Writes to every other page of 768 MiB: more separate pieces of memory than Linux gives a process by default.
#include <stdio.h>
#include <stdlib.h>
int main(void) {
	enum { N = 96 << 10 };
	char *a = calloc(N, 8192);
#pragma omp parallel for
	for (int i = 0; i < N; i++) a[(size_t)i * 8192] = 1 + i % 7;
	long s = 0;
	for (int i = 0; i < N; i++) s += a[(size_t)i * 8192];
	printf("%ld\n", s);
}
