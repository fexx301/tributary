// Correct: 2000 calls hand out 2000 numbers of one sequence, so the next rand() is number 2001. Tributary: number 1 again,
// and both copies drew numbers 1..1000. Prints 1 when right, 0 when the state came back unmoved.
#include <stdio.h>
#include <stdlib.h>
static int r[2000];
int main(void) { srand(1); int first = rand(); srand(1);
#pragma omp parallel for
	for (int i = 0; i < 2000; i++) r[i] = rand();
	printf("%d\n", rand() != first); }
