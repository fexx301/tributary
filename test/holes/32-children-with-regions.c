// Children of the program run regions of their own, at the same time as it does.
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>
int main(void) {
	static long a[4000];
#pragma omp parallel for
	for (int i = 0; i < 4000; i++) a[i] = i; // so that the program listens before it has children
	int out[2]; long all = 0, one;
	if (pipe(out)) return 1;
	fflush(0);
	int child = -1;
	for (int c = 0; c < 3 && child; c++) if (!(child = fork())) child = 0;
	for (int r = 0; r < 5; r++) {
#pragma omp parallel for
		for (int i = 0; i < 4000; i++) a[i] += i + r;
	}
	long s = 0;
	for (int i = 0; i < 4000; i++) s += a[i];
	if (!child) { if (write(out[1], &s, sizeof s) < 0) return 1; _exit(0); }
	for (int c = 0; c < 3; c++) if (read(out[0], &one, sizeof one) == sizeof one) all += one;
	while (wait(0) > 0);
	printf("%ld %ld\n", s, all);
}
