// Correct: 0 neighbours of one colour, in any order of the threads. Tributary: the edges across the split clash.
// Each copy is right against the common base; together they are not (write skew). No word is changed twice.
#include <stdio.h>
#define N 10000
static long colour[N]; // 0: none yet. A ring where i is a neighbour of i + N/2.
int main(void) { int bad = 0;
#pragma omp parallel for
	for (int i = 0; i < N; i++)
#pragma omp critical
		colour[i] = colour[(i + N / 2) % N] == 1 ? 2 : 1;
	for (int i = 0; i < N; i++) bad += colour[i] == colour[(i + N / 2) % N];
	printf("%d\n", bad); }
