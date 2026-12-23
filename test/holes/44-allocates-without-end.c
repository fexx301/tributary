// Allocates 128 GiB in all, and small pieces 20 million times, but never holds much of it; what calloc gives is zero each time.
#include <malloc.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
int main(void) {
	long bad = 0, s = 0;
	for (int i = 0; i < 1 << 17; i++) { char *p = malloc(1 << 20); if (!p) return 1; p[i] = 1; free(p); }
	for (int i = 0; i < 20000000; i++) { char *volatile p = malloc(64); if (!p) return 1; *p = 1; free(p); }
	for (size_t n = 1; n < 300000; n = n * 9 / 8 + 1) for (int k = 0; k < 3; k++) {
		char *p = malloc(n); memset(p, 7, n); free(p);
		p = calloc(n, 1); for (size_t i = 0; i < n; i++) bad += p[i] != 0; memset(p, 9, n);
		p = realloc(p, n + n / 9 + 1); for (size_t i = 0; i < n; i++) bad += p[i] != 9;
		p = realloc(p, n / 3 + 1); for (size_t i = 0; i < n / 3 + 1; i++) bad += p[i] != 9;
		bad += malloc_usable_size(p) < n / 3 + 1; free(p);
	}
	long *a = calloc(1 << 16, sizeof *a);
#pragma omp parallel for
	for (int i = 0; i < 1 << 16; i++) a[i] += i;
	for (int i = 0; i < 1 << 16; i++) s += a[i];
	struct rusage u; getrusage(RUSAGE_SELF, &u);
	printf("%ld wrong bytes, %ld, %s\n", bad, s, u.ru_maxrss < 100 << 10 ? "small" : "large");
}
