// With schedule(static, 1) iteration i is for thread i modulo their number: a rule of OpenMP, on which a program may count if it knows that
// number, whichever way it learnt it. Each thread counts its iterations, and that has to be i over the number of threads. Correct: 0, each time.
#include <omp.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
static void wait_a_bit(void) { nanosleep(&(struct timespec){0, 1000000}, NULL); }
static int count(int way) {
	int wrong = 0, mine = 0, threads = 4;
	if (way == 0) threads = omp_get_max_threads();
	if (way == 1) threads = atoi(getenv("OMP_NUM_THREADS"));
	if (way == 2) omp_set_num_threads(threads = 3);
	if (way < 3) {
#pragma omp parallel for schedule(static, 1) firstprivate(mine) reduction(+ : wrong)
		for (int i = 0; i < 64; i++) { wait_a_bit(); wrong += mine++ != i / threads; }
	} else if (way == 3) {
#pragma omp parallel for schedule(static, 1) firstprivate(mine) reduction(+ : wrong) num_threads(4)
		for (int i = 0; i < 64; i++) { wait_a_bit(); wrong += mine++ != i / 4; }
	} else if (way == 4) {
#pragma omp parallel for schedule(static, 1) firstprivate(mine) reduction(+ : wrong)
		for (int i = 0; i < 64; i++) { wait_a_bit(); wrong += mine++ != i / omp_get_num_threads(); }
	} else if (way == 5) {
#pragma omp parallel firstprivate(mine) reduction(+ : wrong)
		{
			int all = omp_get_num_threads();
#pragma omp for schedule(static, 1) nowait
			for (int i = 0; i < 64; i++) { wait_a_bit(); wrong += mine++ != i / all; }
		}
	} else {
		omp_set_schedule(omp_sched_static, 1);
		threads = omp_get_max_threads();
#pragma omp parallel for schedule(runtime) firstprivate(mine) reduction(+ : wrong)
		for (int i = 0; i < 64; i++) { wait_a_bit(); wrong += mine++ != i / threads; }
	}
	return wrong;
}
int main(void) {
	for (int way = 0; way < 7; way++) { // each in a process that has asked for nothing yet
		fflush(stdout);
		if (!fork()) { printf("%d ", count(way)); fflush(stdout); _exit(0); }
		wait(NULL);
	}
	puts("");
}
