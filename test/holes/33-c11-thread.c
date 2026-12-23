// A thread made the way of C11, not of POSIX, writes while the region runs, on a page that one copy sends.
#include <stdio.h>
#include <threads.h>
#include <time.h>
static struct { volatile int stop; volatile long n; long a[4000]; } s;
static int count(void *x) { while (!s.stop) { s.n++; thrd_sleep(&(struct timespec){0, 100000}, 0); } return 0; }
int main(void) {
	thrd_t t; thrd_create(&t, count, 0);
	thrd_sleep(&(struct timespec){0, 20000000}, 0);
	long before = s.n;
#pragma omp parallel for
	for (int i = 0; i < 4000; i++) { thrd_sleep(&(struct timespec){0, 300000}, 0); s.a[i] = i; }
	long after = s.n;
	s.stop = 1; thrd_join(t, 0);
	long sum = 0; for (int i = 0; i < 4000; i++) sum += s.a[i];
	printf("%ld %s\n", sum, after > before + 50 ? "counted" : "lost count");
}
