// Correct: 64 64 64, 0 failed  (Tributary: 0 0 0, 192 failed, "merged")
// System calls that a computation may make, and that write to its memory. The kernel does not write to a page that is watched.
#define _GNU_SOURCE
#include <sched.h>
#include <stdio.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
int main(void) {
	static cpu_set_t set[64]; static struct timespec at[64], cpu[64]; int a = 0, b = 0, c = 0, failed = 0;
#pragma omp parallel for reduction(+ : failed)
	for (int i = 0; i < 64; i++) failed += sched_getaffinity(0, sizeof set[i], &set[i]) != 0;
#pragma omp parallel for reduction(+ : failed)
	for (int i = 0; i < 64; i++) failed += syscall(SYS_clock_gettime, (long)CLOCK_REALTIME, &at[i]) != 0;
#pragma omp parallel for reduction(+ : failed)
	for (int i = 0; i < 64; i++) failed += clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu[i]) != 0;
	for (int i = 0; i < 64; i++) a += CPU_COUNT(&set[i]) > 0, b += at[i].tv_sec > 0, c += cpu[i].tv_nsec > 0;
	printf("%d %d %d, %d failed\n", a, b, c, failed);
}
