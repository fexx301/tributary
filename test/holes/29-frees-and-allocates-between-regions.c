// Large pieces that come and go between regions, some grown by realloc: what is freed is given back, and what is kept stays.
#include <stdio.h>
#include <stdlib.h>
int main(void) {
	enum { N = 1 << 18 };
	long s = 0; long *kept = malloc(N * sizeof *kept);
	for (int i = 0; i < N; i++) kept[i] = i;
	for (int r = 0; r < 6; r++) {
		long *a = malloc(N * sizeof *a);
		for (int i = 0; i < N; i++) a[i] = r;
		a = realloc(a, 2 * N * sizeof *a);
#pragma omp parallel for
		for (int i = 0; i < N; i++) a[N + i] = a[i] + kept[i];
		for (int i = 0; i < 2 * N; i++) s += a[i];
		free(a);
	}
	for (int i = 0; i < N; i++) s += kept[i];
	printf("%ld\n", s);
}
