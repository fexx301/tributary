// Which reduction a thread comes to depends on what its share of an earlier loop found. holes.sh runs it with one thread, which always comes to the second.
#include <stdio.h>
int main(void) {
	long s = 1;
#pragma omp parallel
	{
		int found = 0;
#pragma omp for nowait
		for (int i = 0; i < 1000; i++) if (i == 999 || i == 1) found = 1;
		if (!found) {
#pragma omp for reduction(+ : s) nowait
			for (int i = 0; i < 20; i++) s += 1;
		} else {
#pragma omp for reduction(* : s) nowait
			for (int i = 0; i < 20; i++) s *= 2;
		}
	}
	printf("%ld\n", s);
}
