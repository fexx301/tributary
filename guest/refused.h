/* What needs the copies to meet, or to run once among them all, or keeps what it knows where the library does not look. */

#define IN_NO_COPY(R, name, params, args, why) R name params { if (number >= 0 && PROGRAMS()) tell(why); return REAL(name) args; }
#define IN_NO_PROGRAM(R, name, params, args, why) R name params { if (copies && PROGRAMS()) { if (number >= 0) tell(why); off = why; } return REAL(name) args; }
IN_NO_COPY(int32_t, __kmpc_reduce, (void *l, int32_t g, int32_t n, size_t s, void *d, Fold *f, void *k), (l, g, n, s, d, f, k), "a reduction that others wait for")
IN_NO_COPY(void, __kmpc_barrier, (void *l, int32_t g), (l, g), "a barrier inside a region")
IN_NO_COPY(int32_t, __kmpc_cancel_barrier, (void *l, int32_t g), (l, g), "a barrier inside a region")
IN_NO_COPY(int32_t, __kmpc_cancel, (void *l, int32_t g, int32_t k), (l, g, k), "a region that can be cancelled")
IN_NO_COPY(int32_t, __kmpc_cancellationpoint, (void *l, int32_t g, int32_t k), (l, g, k), "a region that can be cancelled")
IN_NO_COPY(int32_t, __kmpc_single, (void *l, int32_t g), (l, g), "a part for one thread")
IN_NO_COPY(int32_t, __kmpc_master, (void *l, int32_t g), (l, g), "a part for one thread")
IN_NO_COPY(int32_t, __kmpc_masked, (void *l, int32_t g, int32_t f), (l, g, f), "a part for one thread")
IN_NO_COPY(void, __kmpc_ordered, (void *l, int32_t g), (l, g), "an ordered loop")
IN_NO_COPY(void, __kmpc_doacross_init, (void *l, int32_t g, int32_t n, void *d), (l, g, n, d), "a loop whose iterations wait for each other")
IN_NO_COPY(void *, __kmpc_omp_task_alloc, (void *l, int32_t g, int32_t f, size_t a, size_t b, void *e), (l, g, f, a, b, e), "tasks")
IN_NO_COPY(void, __kmpc_sections_init, (void *l, int32_t g), (l, g), "sections")
void __kmpc_serialized_parallel(void *l, int32_t g) { // a region that runs on one thread, by an if clause; it uses up a num_threads clause
	if (PROGRAMS()) { if (number >= 0) tell("a region inside a region"); pushed = bound = 0; }
	REAL(__kmpc_serialized_parallel)(l, g);
}
IN_NO_COPY(void, __kmpc_flush, (void *l), (l), "a flush, after which a thread may count on what others did")
IN_NO_COPY(void, __kmpc_push_num_teams, (void *l, int32_t g, int32_t t, int32_t n), (l, g, t, n), "teams")
IN_NO_COPY(void, __kmpc_critical, (void *l, int32_t g, void *k), (l, g, k), "a critical section")
IN_NO_COPY(void, __kmpc_critical_with_hint, (void *l, int32_t g, void *k, uint32_t h), (l, g, k, h), "a critical section")
IN_NO_COPY(void, omp_init_lock, (void *k), (k), "a lock")
IN_NO_COPY(void, omp_set_lock, (void *k), (k), "a lock")
IN_NO_COPY(int, omp_test_lock, (void *k), (k), "a lock")
IN_NO_COPY(void, omp_set_nest_lock, (void *k), (k), "a lock")
IN_NO_COPY(int, omp_test_nest_lock, (void *k), (k), "a lock")
IN_NO_COPY(int, pthread_mutex_lock, (pthread_mutex_t *m), (m), "a lock")
IN_NO_COPY(int, pthread_mutex_trylock, (pthread_mutex_t *m), (m), "a lock")
IN_NO_COPY(int, pthread_rwlock_wrlock, (pthread_rwlock_t *m), (m), "a lock")
IN_NO_COPY(int, pthread_rwlock_rdlock, (pthread_rwlock_t *m), (m), "a lock")
IN_NO_COPY(int, pthread_spin_lock, (pthread_spinlock_t *m), (m), "a lock")
IN_NO_COPY(int, pthread_mutex_timedlock, (pthread_mutex_t *m, const struct timespec *t), (m, t), "a lock")
IN_NO_COPY(int, pthread_mutex_clocklock, (pthread_mutex_t *m, clockid_t c, const struct timespec *t), (m, c, t), "a lock")
IN_NO_COPY(int, pthread_rwlock_trywrlock, (pthread_rwlock_t *m), (m), "a lock")
IN_NO_COPY(int, pthread_rwlock_tryrdlock, (pthread_rwlock_t *m), (m), "a lock")
IN_NO_COPY(int, pthread_rwlock_timedwrlock, (pthread_rwlock_t *m, const struct timespec *t), (m, t), "a lock")
IN_NO_COPY(int, pthread_rwlock_timedrdlock, (pthread_rwlock_t *m, const struct timespec *t), (m, t), "a lock")
IN_NO_COPY(int, pthread_spin_trylock, (pthread_spinlock_t *m), (m), "a lock")
IN_NO_COPY(int, pthread_barrier_wait, (pthread_barrier_t *b), (b), "a barrier inside a region")
IN_NO_COPY(int, sem_wait, (sem_t *m), (m), "a lock")
IN_NO_COPY(int, sem_trywait, (sem_t *m), (m), "a lock")
IN_NO_COPY(int, sem_timedwait, (sem_t *m, const struct timespec *t), (m, t), "a lock")
IN_NO_COPY(int, mtx_lock, (mtx_t *m), (m), "a lock")
IN_NO_COPY(int, mtx_trylock, (mtx_t *m), (m), "a lock")
IN_NO_COPY(int, mtx_timedlock, (mtx_t *m, const struct timespec *t), (m, t), "a lock")
IN_NO_COPY(void, flockfile, (FILE *f), (f), "a lock")
IN_NO_COPY(int, ftrylockfile, (FILE *f), (f), "a lock")
extern int omp_get_ancestor_thread_num(int), __cxa_atexit(void (*)(void *), void *, void *);
IN_NO_COPY(int, omp_get_ancestor_thread_num, (int l), (l), "a region that asks which thread it is on")
IN_NO_COPY(pid_t, gettid, (void), (), "a region that asks which thread it is on")
IN_NO_COPY(pthread_t, pthread_self, (void), (), "a region that asks which thread it is on")
IN_NO_COPY(int, sched_getcpu, (void), (), "a region that asks which processor it is on")
IN_NO_COPY(int, sched_yield, (void), (), "a wait for other iterations")
IN_NO_COPY(int, __cxa_atexit, (void (*f)(void *), void *x, void *d), (f, x, d), "something left to do at the end")
IN_NO_COPY(int, on_exit, (void (*f)(int, void *), void *x), (f, x), "something left to do at the end")
IN_NO_COPY(int, rand, (void), (), "libc's random numbers")
IN_NO_COPY(void, srand, (unsigned s), (s), "libc's random numbers")
IN_NO_COPY(long, random, (void), (), "libc's random numbers")
IN_NO_COPY(void, srandom, (unsigned s), (s), "libc's random numbers")
IN_NO_COPY(double, drand48, (void), (), "libc's random numbers")
IN_NO_COPY(long, lrand48, (void), (), "libc's random numbers")
IN_NO_COPY(long, mrand48, (void), (), "libc's random numbers")
IN_NO_COPY(void, srand48, (long s), (s), "libc's random numbers")
IN_NO_COPY(uint32_t, arc4random, (void), (), "libc's random numbers")
IN_NO_COPY(uint32_t, arc4random_uniform, (uint32_t n), (n), "libc's random numbers")
IN_NO_COPY(void, arc4random_buf, (void *to, size_t n), (to, n), "libc's random numbers")
IN_NO_COPY(ssize_t, getrandom, (void *to, size_t n, unsigned f), (to, n, f), "libc's random numbers")
IN_NO_COPY(int, getentropy, (void *to, size_t n), (to, n), "libc's random numbers")
IN_NO_COPY(char *, strtok, (char *s, const char *d), (s, d), "strtok, which remembers")
IN_NO_COPY(int, setenv, (const char *n, const char *v, int o), (n, v, o), "the environment changed")
IN_NO_COPY(int, putenv, (char *s), (s), "the environment changed")
IN_NO_COPY(int, unsetenv, (const char *n), (n), "the environment changed")
IN_NO_PROGRAM(int, pthread_create, (pthread_t *t, const pthread_attr_t *a, void *(*f)(void *), void *x), (t, a, f, x), "it has threads of its own")
IN_NO_PROGRAM(int, pthread_key_create, (pthread_key_t *k, void (*f)(void *)), (k, f), "it keeps things for each thread")
IN_NO_PROGRAM(int, thrd_create, (thrd_t *t, thrd_start_t f, void *x), (t, f, x), "it has threads of its own")
IN_NO_PROGRAM(int, timer_create, (clockid_t c, struct sigevent *e, timer_t *t), (c, e, t), "it sets timers, which would go off in every copy")
IN_NO_PROGRAM(int, setitimer, (__itimer_which_t w, const struct itimerval *n, struct itimerval *o), (w, n, o), "it sets timers, which would go off in every copy")
IN_NO_PROGRAM(unsigned, alarm, (unsigned s), (s), "it sets timers, which would go off in every copy")
IN_NO_PROGRAM(void *, __kmpc_threadprivate_cached, (void *l, int32_t g, void *d, size_t n, void ***c), (l, g, d, n, c), "it has thread-local variables")
IN_NO_PROGRAM(void *, sbrk, (intptr_t by), (by), "it moves the end of its data")
IN_NO_PROGRAM(int, brk, (void *to), (to), "it moves the end of its data")
IN_NO_PROGRAM(void *, shmat, (int id, const void *at, int f), (id, at, f), "it shares memory")
IN_NO_PROGRAM(void *, omp_alloc, (size_t n, uintptr_t a), (n, a), "it allocates from libomp")
IN_NO_PROGRAM(void *, omp_calloc, (size_t n, size_t s, uintptr_t a), (n, s, a), "it allocates from libomp")
IN_NO_PROGRAM(void *, omp_aligned_alloc, (size_t l, size_t n, uintptr_t a), (l, n, a), "it allocates from libomp")
IN_NO_PROGRAM(void *, omp_aligned_calloc, (size_t l, size_t n, size_t s, uintptr_t a), (l, n, s, a), "it allocates from libomp")
IN_NO_PROGRAM(void *, omp_realloc, (void *p, size_t n, uintptr_t a, uintptr_t b), (p, n, a, b), "it allocates from libomp")
IN_NO_PROGRAM(void *, __kmpc_alloc, (int g, size_t n, uintptr_t a), (g, n, a), "it allocates from libomp")
IN_NO_PROGRAM(void *, __kmpc_aligned_alloc, (int g, size_t l, size_t n, uintptr_t a), (g, l, n, a), "it allocates from libomp")
IN_NO_PROGRAM(void *, kmp_malloc, (size_t n), (n), "it allocates from libomp")
IN_NO_PROGRAM(void *, kmp_calloc, (size_t n, size_t s), (n, s), "it allocates from libomp")
IN_NO_PROGRAM(void *, kmp_aligned_malloc, (size_t n, size_t l), (n, l), "it allocates from libomp")
void *mremap(void *at, size_t from, size_t to, int flags, ...) {
	va_list v; va_start(v, flags); void *where = flags & MREMAP_FIXED ? va_arg(v, void *) : NULL; va_end(v);
	if (copies && PROGRAMS()) { if (number >= 0) tell("memory mapped inside a region"); off = "it moves its mappings"; }
	return (void *)syscall(SYS_mremap, at, from, to, flags, where);
}
// A program that calls the kernel itself goes round all that is followed here
long syscall(long n, ...) {
	va_list v; va_start(v, n); long a[6]; for (int i = 0; i < 6; i++) a[i] = va_arg(v, long); va_end(v);
	if (copies && PROGRAMS()) {
		if (number >= 0) tell("a system call of the program's own");
		if (n == SYS_mmap || n == SYS_mremap || n == SYS_mprotect || n == SYS_brk || n == SYS_shmat || n == SYS_clone || n == SYS_clone3 || n == SYS_io_uring_setup)
			off = "it calls the kernel itself for memory or threads";
	}
	return REAL(syscall)(n, a[0], a[1], a[2], a[3], a[4], a[5]); // libc's, so that the filter of a copy sees who calls
}
// The kernel does not write to a page that is watched, it says EFAULT. So what it tells goes by way of the stack, or the region stays
IN_NO_COPY(int, sched_getaffinity, (pid_t p, size_t n, cpu_set_t *s), (p, n, s), "a region that asks which processors it has")
IN_NO_COPY(int, getcpu, (unsigned *c, unsigned *n), (c, n), "a region that asks which processor it is on")
IN_NO_COPY(int, sigprocmask, (int h, const sigset_t *s, sigset_t *o), (h, s, o), "signals held back inside a region")
IN_NO_COPY(int, pthread_sigmask, (int h, const sigset_t *s, sigset_t *o), (h, s, o), "signals held back inside a region")
IN_NO_COPY(int, sigaltstack, (const stack_t *s, stack_t *o), (s, o), "a stack for signals inside a region")
IN_NO_COPY(int, fstat, (int f, struct stat *s), (f, s), "a file used inside a region")
int ioctl(int f, unsigned long r, ...) {
	va_list v; va_start(v, r); void *with = va_arg(v, void *); va_end(v);
	if (number >= 0 && PROGRAMS()) tell("a file used inside a region");
	return REAL(ioctl)(f, r, with);
}
#define BY_THE_STACK(name, params, T, to, args) int name params { T own; int failed = REAL(name) args; if (!failed && to) *to = own; return failed; }
// These return a place in libc's own memory, which is not watched. So the program gets what is there in memory of its own
#define ITS_OWN(R, name, params, args, size) R *name params { \
	static R *own; R *got = REAL(name) args; \
	if (!copies || !got || !PROGRAMS() || (!own && !(own = take(128, 16)))) return got; \
	return memcpy(own, got, size); }
ITS_OWN(struct tm, gmtime, (const time_t *t), (t), sizeof *got)
ITS_OWN(struct tm, localtime, (const time_t *t), (t), sizeof *got)
ITS_OWN(char, asctime, (const struct tm *t), (t), strlen(got) + 1)
ITS_OWN(char, ctime, (const time_t *t), (t), strlen(got) + 1)
BY_THE_STACK(clock_gettime, (clockid_t c, struct timespec *t), struct timespec, t, (c, &own))
BY_THE_STACK(clock_getres, (clockid_t c, struct timespec *t), struct timespec, t, (c, &own))
BY_THE_STACK(gettimeofday, (struct timeval *restrict t, void *restrict z), struct timeval, t, (&own, z))
