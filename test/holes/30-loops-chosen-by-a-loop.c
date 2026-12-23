// A thread comes to the second loop only if it found something in the first. holes.sh runs it with one thread, which always does.
#include <stdio.h>
int main(void) {
	static int a[1000];
#pragma omp parallel
	{
		int found = 0;
#pragma omp for nowait
		for (int i = 0; i < 1000; i++) if (i == 1) found = 1;
		if (found) {
#pragma omp for nowait
			for (int i = 0; i < 1000; i++) a[i] = i;
		}
	}
	long s = 0;
	for (int i = 0; i < 1000; i++) s += a[i];
	printf("%ld\n", s);
}
