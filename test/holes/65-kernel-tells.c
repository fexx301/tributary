// What the kernel tells goes straight into the program's memory. It does not write to a page that is watched, and only says so
#include <signal.h>
#include <stdio.h>
#include <sys/time.h>
#include <time.h>
enum { N = 4000 };
static struct timespec grain[N]; static struct timeval at[N]; static sigset_t held[N];
int main(void) {
	sigset_t some; sigemptyset(&some); sigaddset(&some, SIGUSR1); sigprocmask(SIG_BLOCK, &some, NULL);
	long good = 0;
#pragma omp parallel for
	for (int i = 0; i < N; i++) { clock_getres(CLOCK_PROCESS_CPUTIME_ID, &grain[i]); gettimeofday(&at[i], NULL); }
#pragma omp parallel for
	for (int i = 0; i < N; i++) pthread_sigmask(SIG_BLOCK, NULL, &held[i]);
	for (int i = 0; i < N; i++) good += (grain[i].tv_nsec > 0) + (at[i].tv_sec > 1700000000) + sigismember(&held[i], SIGUSR1);
	printf("%ld of %d\n", good, 3 * N);
}
