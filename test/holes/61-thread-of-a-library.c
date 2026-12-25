// Correct: 0 times  (Tributary, with processes for copies: 5 times, "merged")
// A library starts a thread as it is loaded. That goes on counting while the region is out, and the page that one copy sends has
// the count of before.
#include <pthread.h>
#include <stdio.h>
#include <unistd.h>
struct Shared { volatile long count; double a[511]; } __attribute__((aligned(4096)));
#ifdef LIB
struct Shared shared;
static void *go_on(void *x) { for (;; usleep(1000)) shared.count++; return x; }
__attribute__((constructor)) static void start(void) { pthread_t t; pthread_create(&t, 0, go_on, 0); }
#else
extern struct Shared shared; static double far[64];
int main(void) {
	int back = 0;
	for (int r = 0; r < 5; r++) {
		usleep(50000);
		long before = shared.count;
#pragma omp parallel for schedule(static)
		for (int i = 0; i < 64; i++) { usleep(8000); if (i) far[i] = i; else shared.a[0] = r + 1; }
		back += shared.count < before + 20;
	}
	printf("the count went back %d times\n", back);
}
#endif
