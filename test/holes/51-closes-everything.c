// Closes every file between two regions, and so the library's too.
#include <stdio.h>
#include <unistd.h>
int main(void) {
	static long a[1000];
#pragma omp parallel for
	for (int i = 0; i < 1000; i++) a[i] = i;
	for (int f = 3; f < 100; f++) close(f);
#pragma omp parallel for
	for (int i = 0; i < 1000; i++) a[i] += i;
	long s = 0;
	for (int i = 0; i < 1000; i++) s += a[i];
	printf("%ld\n", s);
}
