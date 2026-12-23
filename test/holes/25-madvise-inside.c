// A region that empties pages with madvise: no write is seen, and the original would keep what was there.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
int main(void) {
	enum { N = 64, P = 4096 };
	char *a = aligned_alloc(P, N * P);
	memset(a, 1, N * P);
#pragma omp parallel for
	for (int i = 0; i < N; i++) madvise(a + (size_t)i * P, P, MADV_DONTNEED);
	long s = 0;
	for (int i = 0; i < N * P; i++) s += a[i];
	printf("%ld\n", s);
}
