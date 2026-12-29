// How a processor rounds is kept by each of its threads. The main one is in the region too: on ARM what is set there still holds after it, and on x86-64
// libomp puts it back.
#include <fenv.h>
#include <stdio.h>
#pragma STDC FENV_ACCESS ON
int main(void) {
	enum { N = 4000 };
	static double a[N]; volatile double one = 1, three = 3; double sum = 0;
#pragma omp parallel
	{
		fesetround(FE_UPWARD);
#pragma omp for nowait
		for (int i = 0; i < N; i++) { volatile double x = i; a[i] = x / 3; }
	}
	const int before = fegetround() == FE_UPWARD; const double third = one / three;
	fesetround(FE_TONEAREST);
#pragma omp parallel for schedule(static)
	for (int i = 0; i < N; i++) { fesetround(FE_DOWNWARD); volatile double x = i; a[i] += x / 7; }
	const int in = fegetround() == FE_DOWNWARD;
	fesetround(FE_TONEAREST);
#pragma omp parallel for // and back again, as it should be: this one can be shared out
	for (int i = 0; i < N; i++) { fesetround(FE_UPWARD); volatile double x = i; a[i] += x / 9; fesetround(FE_TONEAREST); }
	for (int i = 0; i < N; i++) sum += a[i];
	printf("%d %d %a %a\n", before, in, third, sum);
}
