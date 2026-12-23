// Signals that the program handles come while the region runs, to a page that one copy sends.
#include <signal.h>
#include <stdio.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
static struct { volatile sig_atomic_t told; double a[4000]; } g;
static void tell(int s) { g.told = 1; }
int main(void) {
	signal(SIGUSR1, tell);
	fflush(0);
	if (!fork()) { usleep(100000); kill(getppid(), SIGUSR1); _exit(0); }
#pragma omp parallel for
	for (int i = 0; i < 4000; i++) { struct timespec t = {0, 400000}; while (nanosleep(&t, &t)); g.a[i] = i; }
	wait(0);
	double s = 0;
	for (int i = 0; i < 4000; i++) s += g.a[i];
	printf("told %d, %g\n", (int)g.told, s);
}
