// Static loops: one whose last rows take most of the time, and one where each thread goes on from its last iteration, and works out by itself where it begins.
#include <stdio.h>
#include <math.h>
int main(void) {
	enum { N = 4096 };
	static double a[N], b[N]; static int c[N]; int end = 0;
#pragma omp parallel for lastprivate(end)
	for (int i = 0; i < N; i++) { double x = i; for (int k = 0; k < (i > 3500 ? 20000 : 20); k++) x = sin(x) + i; a[i] = x; end = i; }
#pragma omp parallel
	{
		int begun = 0; double sum = 0;
#pragma omp for schedule(static) nowait
		for (int i = 0; i < N; i++) {
			if (!begun) { begun = 1; for (int k = 0; k < i; k++) sum += k * 0.5; }
			sum += i * 0.5; b[i] = sum;
		}
	}
#pragma omp parallel for
	for (int i = N - 1; i >= 0; i -= 3) c[i] = i;
	double s = 0; long t = 0;
	for (int i = 0; i < N; i++) s += a[i] + b[i], t += c[i];
	printf("%.6f %ld %d\n", s, t, end);
}
