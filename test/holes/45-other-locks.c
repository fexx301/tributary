// No two that lie N/2 apart may get the same colour, which each lock here sees to.
#define _GNU_SOURCE
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <threads.h>
#include <time.h>
enum { N = 4000 };
static long c[N];
static int bad(void) { int n = 0; for (int i = 0; i < N; i++) n += c[i] == c[(i + N / 2) % N], c[i] = 0; return n; }
#define COLOUR(lock, unlock) \
	_Pragma("omp parallel for") for (int i = 0; i < N; i++) { lock; c[i] = c[(i + N / 2) % N] == 1 ? 2 : 1; unlock; } \
	printf("%d ", bad());
int main(void) {
	static sem_t s; static mtx_t m; static pthread_mutex_t p = PTHREAD_MUTEX_INITIALIZER; static pthread_rwlock_t r = PTHREAD_RWLOCK_INITIALIZER;
	const struct timespec late = {1l << 40, 0};
	sem_init(&s, 0, 1); mtx_init(&m, mtx_plain);
	COLOUR(sem_wait(&s), sem_post(&s))
	COLOUR(while (sem_trywait(&s)), sem_post(&s))
	COLOUR(mtx_lock(&m), mtx_unlock(&m))
	COLOUR(pthread_mutex_timedlock(&p, &late), pthread_mutex_unlock(&p))
	COLOUR(pthread_rwlock_timedwrlock(&r, &late), pthread_rwlock_unlock(&r))
	COLOUR(flockfile(stdin), funlockfile(stdin))
	puts("");
}
