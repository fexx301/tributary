// Correct: 1998000  (Tributary, 2+ copies: 0, "merged")
// Rows allocated in one region (first touch), written in the next. track() watches part 0 only; the rows are in parts 1..N.
#include <stdio.h>
#include <stdlib.h>
int main(void) { static long *row[1000]; long s = 0;
#pragma omp parallel for
	for (int i = 0; i < 1000; i++) row[i] = calloc(4, 8);
#pragma omp parallel for
	for (int i = 0; i < 1000; i++) for (int j = 0; j < 4; j++) row[i][j] = i;
	for (int i = 0; i < 1000; i++) for (int j = 0; j < 4; j++) s += row[i][j];
	printf("%ld\n", s); }
