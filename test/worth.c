// A loop that is not worth a fork, and becomes so: 200 short rounds, then 6 long ones. merge.sh counts the forks.
#include <stdio.h>
#include <time.h>
int main(void) {
	enum { N = 64 };
	static long a[N];
	for (int r = 0; r < 206; r++) {
#pragma omp parallel for
		for (int i = 0; i < N; i++) { if (r >= 200) nanosleep(&(struct timespec){0, 20000000}, 0); a[i] = a[i] * 3 + i + r; }
	}
	unsigned long s = 0;
	for (int i = 0; i < N; i++) s = s * 31 + a[i];
	printf("%lu\n", s);
}
