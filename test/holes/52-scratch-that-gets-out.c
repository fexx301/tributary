// Memory that a thread makes for itself outside the loop, but tells the others of: every thread would add one at home, once.
#include <stdio.h>
#include <stdlib.h>
static long *kept[64]; static int n;
int main(void) {
	static long a[1000];
#pragma omp parallel
	{
		long *own = calloc(8, sizeof *own);
		int at = __atomic_fetch_add(&n, 1, __ATOMIC_SEQ_CST);
		own[0] = 5; kept[at] = own;
#pragma omp for nowait
		for (int i = 0; i < 1000; i++) a[i] = i;
	}
	long s = 0;
	for (int i = 0; i < n; i++) s += kept[i][0];
	printf("%d %ld %ld\n", n, s, a[999]);
}
