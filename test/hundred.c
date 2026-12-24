// Many short regions, one right after the other: each forks the machine, and so leaves it a layer of memory more.
#include <stdio.h>
#include <stdlib.h>
int main(int c, char **v) {
	enum { N = 1 << 16 };
	static long a[N];
	int rounds = c > 1 ? atoi(v[1]) : 100;
	for (int r = 0; r < rounds; r++) {
#pragma omp parallel for
		for (int i = 0; i < N; i++) a[i] = a[i] * 3 + i + r;
	}
	unsigned long s = 0;
	for (int i = 0; i < N; i++) s = s * 31 + a[i];
	printf("%d rounds: %lu\n", rounds, s);
}
