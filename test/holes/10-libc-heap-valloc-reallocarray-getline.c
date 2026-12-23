// Correct: 4096 4096 4096. Tributary: 0 0 0. valloc, reallocarray(NULL, ..) and getline end in libc's own heap, which is not watched.
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern void *valloc(size_t); extern void *reallocarray(void *, size_t, size_t);
int main(void) { char *a = valloc(4096), *b = reallocarray(NULL, 4096, 1), *c = NULL; size_t n = 0; long s = 0, t = 0, u = 0;
	memset(a, 0, 4096); memset(b, 0, 4096);
	FILE *f = tmpfile(); for (int i = 0; i < 4096; i++) fputc('0', f); fputc('\n', f); rewind(f); (void)!getline(&c, &n, f);
#pragma omp parallel for
	for (int i = 0; i < 4096; i++) { a[i] = 1; b[i] = 1; c[i] = '1'; }
	for (int i = 0; i < 4096; i++) s += a[i], t += b[i], u += c[i] - '0';
	printf("%ld %ld %ld\n", s, t, u); }
