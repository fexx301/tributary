// Copies with teams of different sizes still cut the loop alike: nothing left out, done twice, or done behind its end.
#include <stdio.h>
#include <math.h>
int main(void) {
	enum { N = 4096 };
	static long c[4 * N]; long less = 0, more = 0, behind = 0;
	for (int r = 0; r < 5; r++) {
		for (int i = 0; i < 4 * N; i++) c[i] = 0;
#pragma omp parallel for
		for (int i = 0; i < N; i++) { double x = i; for (int k = 0; k < 200; k++) x = sin(x) + i; c[i] += 1 + (x < -1e9); }
		for (int i = 0; i < N; i++) less += c[i] < 1, more += c[i] > 1;
		for (int i = N; i < 4 * N; i++) behind += c[i] != 0;
	}
	printf("%ld left out, %ld done twice, %ld behind the end\n", less, more, behind);
}
