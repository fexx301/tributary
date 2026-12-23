// OMP_NUM_THREADS=8, 2 copies. Correct: 1000000000 999999999. Tributary: the stride is 16 chunks, 2e9, so from the third thread on
// "next chunk" passes 2^31 and negative iterations run. libomp alone strides by 8 chunks, 1e9, and stays inside 32 bits.
#include <stdio.h>
int main(void) { long n = 0; int most = 0;
#pragma omp parallel for schedule(static, 125000000) reduction(+ : n) reduction(max : most)
	for (int i = 0; i < 1000000000; i++) { n += (i & 1) + !(i & 1); if (i > most) most = i; }
	printf("%ld %d\n", n, most); }
