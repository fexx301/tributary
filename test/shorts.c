// Every type of number side by side, with no word given: shares begin where 8 bytes do.
#include <stdio.h>
#include <stdlib.h>
int main(void) {
	enum { N = 100003 };
	char *a = malloc(N); short *b = malloc(N * sizeof *b); int *c = malloc(N * sizeof *c);
#pragma omp parallel for
	for (int i = 0; i < N; i++) a[i] = i % 100, b[i] = i % 1000, c[i] = i;
	long s = 0;
	for (int i = 0; i < N; i++) s += a[i] * 3 + b[i] * 5 + c[i];
	printf("%ld\n", s);
}
