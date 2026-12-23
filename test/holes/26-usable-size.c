// Asks how large an allocation is, as some containers do, and uses all of it.
#include <malloc.h>
#include <stdio.h>
#include <string.h>
int main(void) {
	int bad = 0;
	for (size_t n = 1; n < 5000; n += 7) { char *p = malloc(n); size_t u = malloc_usable_size(p); if (u < n || u > n + 64) bad++; else memset(p, 1, u); }
	int s = 0;
#pragma omp parallel for reduction(+ : s)
	for (int i = 0; i < 1000; i++) s += i;
	printf("%d %d\n", bad, s);
}
