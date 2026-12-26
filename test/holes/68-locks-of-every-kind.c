// Locks that a program makes itself, of each thing that one can be made of. Of two seats one may be taken, so 32 of 32 pairs, for each
// kind: with the locks on the stack of main, and in a page that the loop has written to before.
#include <stdatomic.h>
#include <stdio.h>
#include <time.h>
enum { PAIRS = 32, KINDS = 6 };
typedef struct { long came[2]; atomic_flag flag; _Atomic int lock; long seat[2]; } Pair;
static void take(Pair *p, int kind) {
	int none = 0;
	switch (kind) {
	case 0: while (atomic_flag_test_and_set_explicit(&p->flag, memory_order_acquire)); break;
	case 1: while (atomic_exchange_explicit(&p->lock, 1, memory_order_acquire)); break;
	case 2: while (!atomic_compare_exchange_weak(&p->lock, &none, 1)) none = 0; break;
	case 3: while (atomic_fetch_add(&p->lock, 1)) atomic_fetch_sub(&p->lock, 1); break;
	case 4: while (atomic_fetch_or(&p->lock, 4) & 4); break;
	case 5: while (__sync_lock_test_and_set(&p->came[0], 1)); break;
	}
}
static void let(Pair *p, int kind) {
	switch (kind) {
	case 0: atomic_flag_clear_explicit(&p->flag, memory_order_release); break;
	case 1: case 2: atomic_store_explicit(&p->lock, 0, memory_order_release); break;
	case 3: atomic_fetch_sub(&p->lock, 1); break;
	case 4: atomic_fetch_and(&p->lock, ~4); break;
	case 5: __sync_lock_release(&p->came[0]); break;
	}
}
static int seats(Pair *all, int kind) {
	int n = 0;
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 2 * PAIRS; i++) {
		Pair *p = &all[i % PAIRS]; int side = i / PAIRS;
		if (kind != 5) p->came[side] = 1;
		nanosleep(&(struct timespec){0, 1000000}, NULL);
		take(p, kind);
		if (!p->seat[!side]) p->seat[side] = 1;
		let(p, kind);
	}
	for (int i = 0; i < PAIRS; i++) n += all[i].seat[0] + all[i].seat[1];
	return n;
}
int main(void) {
	static Pair page[KINDS][PAIRS] __attribute__((aligned(4096)));
	for (int kind = 0; kind < KINDS; kind++) {
		Pair stack[PAIRS] = {0};
		printf("%d %d ", seats(stack, kind), seats(page[kind], kind));
	}
	puts("");
}
