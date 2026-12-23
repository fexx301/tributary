// x86-64. Correct: 2.5. Tributary, 2 copies: 3. Copy 0 changes the mantissa's 8 bytes only (1 -> 1.5), copy 1 the exponent's only (1 -> 2).
#include <stdio.h>
int main(void) { static long double x = 1; const long double d[2] = {0.5L, 1};
#pragma omp parallel for schedule(static, 1)
	for (int i = 0; i < 2; i++)
#pragma omp critical
		x += d[i];
	printf("%Lg\n", x); }
