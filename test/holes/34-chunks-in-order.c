// Each iteration goes on from the one before it in its chunk, which one thread runs in order.
#include <stdio.h>
int main(void) {
	enum { N = 6000 };
	static long a[N], b[N];
#pragma omp parallel for schedule(dynamic, 3)
	for (int i = 0; i < N; i++) a[i] = i % 3 ? a[i - 1] + 1 : 1;
#pragma omp parallel for schedule(dynamic, 125)
	for (int i = 0; i < N; i++) b[i] = i % 125 ? b[i - 1] + 1 : 1;
	long s = 0;
	for (int i = 0; i < N; i++) s += a[i] + b[i];
	printf("%ld\n", s);
}
