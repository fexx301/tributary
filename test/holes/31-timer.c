// A timer counts while the region runs: the original counts on while it waits, on a page that one copy sends.
#include <signal.h>
#include <stdio.h>
#include <sys/time.h>
#include <time.h>
static struct { volatile int ticks; long a[4000]; } s;
static void tick(int x) { s.ticks++; }
int main(void) {
	struct itimerval each = {{0, 10000}, {0, 10000}}, none = {0};
	signal(SIGALRM, tick);
	setitimer(ITIMER_REAL, &each, 0);
	struct timespec from, to;
	clock_gettime(CLOCK_MONOTONIC, &from);
#pragma omp parallel for
	for (int i = 0; i < 4000; i++) { struct timespec t = {0, 500000}; while (nanosleep(&t, &t)); s.a[i] = i; }
	clock_gettime(CLOCK_MONOTONIC, &to);
	setitimer(ITIMER_REAL, &none, 0);
	double want = (to.tv_sec - from.tv_sec) * 100 + (to.tv_nsec - from.tv_nsec) / 1e7;
	printf("%s\n", s.ticks > want * 0.7 && s.ticks < want * 1.3 ? "counted" : "lost count");
}
