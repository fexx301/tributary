// Loops that take longer than TRIBUTARY_LIMIT as lost.sh sets it. The first is dealt out, so its copies can say that they get on. The second adds up with a static
// schedule and is not. Of that one the original can only know how long it should take, if it has tried it.
#include <stdio.h>
#include <time.h>
static void work(long ms) { nanosleep(&(struct timespec){0, ms * 1000000}, NULL); }
int main(void) {
	enum { N = 40, M = 3000 };
	static long a[N]; long sum = 0;
#pragma omp parallel for schedule(dynamic, 1)
	for (int i = 0; i < N; i++) work(100), a[i] = i;
#pragma omp parallel for reduction(+ : sum)
	for (int i = 0; i < M; i++) work(1), sum += i % 7;
	for (int i = 0; i < N; i++) sum += a[i];
	printf("%ld\n", sum);
}
