// OMP_DYNAMIC=true (or a copy that cannot start all its threads). Correct: 100000. Tributary: chunks are dealt by
// threads * copies, so copies with teams of 3 and 4 do some chunks twice and some never.
#include <stdio.h>
int main(void) { long n = 0;
#pragma omp parallel for schedule(static, 1) reduction(+ : n)
	for (int i = 0; i < 100000; i++) n++;
	printf("%ld\n", n); }
