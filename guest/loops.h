/* Inside a region: each copy gets its share of a loop's iterations, and libomp shares that out among its threads. */

static int empty(void) { return phantom || rehearsing; }
static int sharing(void) { return number >= 0 || phantom; }

// Where share n of so many begins: at a multiple of 8 if there are many, so that small numbers side by side in 8 bytes stay with
// one copy
static uint64_t cut(uint64_t trip, uint64_t n, uint64_t of) {
	uint64_t at = (__uint128_t)trip * n / of;
	return n < of && trip >= 512ul * copies ? at & ~7ul : at;
}
static uint64_t try_loop(uint64_t trip, uint64_t *n) { // where in the loop a trial runs, and how many iterations
	*n = trial_n < trip ? trial_n : trip;
	loop_trip = trip; loop_began = now();
	return (trip - *n) * trial_at / 63;
}
static void tried_loop(uint64_t trip) {
	double took = now() - loop_began;
	loop_ran += took;
	if (trip) estimate += took / (trial_n < trip ? trial_n : trip) * trip;
}
void __kmpc_for_static_fini(void *l, int32_t g) { if (trying) tried_loop(loop_trip); else REAL(__kmpc_for_static_fini)(l, g); }
#define TRIP(from, to, step) (step > 0 ? (to < from ? 0 : ((uint64_t)to - (uint64_t)from) / (uint64_t)step + 1) : (to > from ? 0 : ((uint64_t)from - (uint64_t)to) / (uint64_t)-(int64_t)step + 1))
#define SHARE(T, S) static int share_##T(T *from, T *to, S step) { /* 0 when it holds the loop's last iteration */ \
	looped = 1; \
	if (empty()) { *from = step > 0; *to = step > 0 ? 0 : 1; return 1; } \
	if (step > 0 ? *to < *from : *to > *from) return 0; \
	uint64_t trip = step > 0 ? ((uint64_t)*to - (uint64_t)*from) / (uint64_t)step + 1 : ((uint64_t)*from - (uint64_t)*to) / (uint64_t)-(int64_t)step + 1; \
	uint64_t first = cut(trip, piece_of ? piece : number, piece_of ? piece_of : copies), end = cut(trip, (piece_of ? piece : number) + 1, piece_of ? piece_of : copies); \
	T start = *from; \
	if (first == end) { *from = step > 0; *to = step > 0 ? 0 : 1; return 1; } \
	*from = start + (T)(first * (uint64_t)(int64_t)step); *to = start + (T)((end - 1) * (uint64_t)(int64_t)step); \
	return end != trip; }
SHARE(int32_t, int32_t) SHARE(uint32_t, int32_t) SHARE(int64_t, int64_t) SHARE(uint64_t, int64_t)

// A region is rehearsed, and its reduction folded, on one thread: it must not see that, or it may take another way through.
extern int omp_in_parallel(void), omp_get_active_level(void), omp_get_team_size(int);
static int team(void) { return pushed ? pushed : REAL(omp_get_max_threads)(); }
// Who knows how many threads there are can count on it that no more come by: then no loop is dealt out in pieces. Of a loop in
// chunks it can work out which of them come to one thread, and more threads would each get others
static int in_chunks;
static void asks(void) {
	asked |= ASKED;
	if (number >= 0 && (in_pieces || in_chunks) && !rehearsing) tell("a loop that asks how many threads there are");
}
extern int omp_get_num_procs(void), omp_get_thread_limit(void);
int omp_get_max_threads(void) { if (PROGRAMS()) asks(); return REAL(omp_get_max_threads)(); }
int omp_get_num_procs(void) { if (PROGRAMS()) asks(); return REAL(omp_get_num_procs)(); }
int omp_get_thread_limit(void) { if (PROGRAMS()) asks(); return REAL(omp_get_thread_limit)(); }
void omp_set_num_threads(int n) { if (PROGRAMS()) asks(), sets = 1; REAL(omp_set_num_threads)(n); }
char *getenv(const char *name) {
	if (!strcmp(name, "OMP_NUM_THREADS") && (!started || PROGRAMS())) {
		asked |= READ;
		if (number >= 0 && in_chunks) tell("a loop that asks how many threads there are");
	}
	return REAL(getenv)(name);
}
int omp_get_num_threads(void) { if (PROGRAMS()) asks(); return (empty() || trying) && PROGRAMS() ? team() : REAL(omp_get_num_threads)(); }
int omp_get_team_size(int level) {
	if (PROGRAMS()) asks();
	return (empty() || trying) && PROGRAMS() && level == 1 ? team() : REAL(omp_get_team_size)(level);
}
int omp_in_parallel(void) { return (empty() || trying) && PROGRAMS() ? team() > 1 : REAL(omp_in_parallel)(); }
int omp_get_active_level(void) { return (empty() || trying) && PROGRAMS() ? team() > 1 : REAL(omp_get_active_level)(); }
int omp_get_thread_num(void) {
	if (number >= 0 && PROGRAMS()) tell("a region that asks which thread it is on");
	return REAL(omp_get_thread_num)();
}

// Libomp's kinds of schedule; the marks are for monotonic or not
enum { MARKS = 3 << 29, CHUNKED = 33, STATIC = 34, DYNAMIC = 35, GUIDED = 36, RUNTIME = 37, ORDERED = 64 };
static __thread int not_last;
static void met_chunks(int kind) { // chunk n is for thread n modulo the number of threads: that is a rule of OpenMP
	int set, chunk;
	if (kind == RUNTIME) { REAL(omp_get_schedule)(&set, &chunk); if ((set & INT_MAX) == 1 && chunk > 0) kind = CHUNKED; }
	if (number < 0 || kind != CHUNKED) return;
	in_chunks = 1;
	if (asked || pushed) tell("a loop in chunks, and it knows how many threads there are");
}
#define LOOPS(N, T, S) \
	void __kmpc_dispatch_init_##N(void *l, int32_t g, int32_t kind, T from, T to, S step, S chunk) { \
		if (number >= 0 && (kind & ~MARKS) >= ORDERED) tell("an ordered loop"); \
		int plain = kind & ~MARKS; \
		met_chunks(plain); \
		if (trying) { \
			if (plain >= ORDERED) tell("an ordered loop"); \
			uint64_t trip = TRIP(from, to, step), n, at = try_loop(trip, &n); \
			turn.on = 1; turn.guided = 1; turn.trip = trip; turn.chunk = 1; turn.at = at; turn.to = at + n; turn.base = from; turn.step = (int64_t)step; \
			return; } \
		if (sharing()) met(__builtin_return_address(0)); \
		other_loops += rehearsing; \
		turn.on = number >= 0 && !empty() && (plain == DYNAMIC || plain == GUIDED); \
		if (turn.on) { \
			if (loops_met == DEALT) tell("more loops than it deals out"); \
			turn.guided = plain == GUIDED; turn.loop = loops_met++; turn.chunk = chunk > 0 ? chunk : 1; turn.at = turn.to = 0; turn.base = from; turn.step = (int64_t)step; \
			turn.trip = step > 0 ? (to < from ? 0 : ((uint64_t)to - (uint64_t)from) / (uint64_t)step + 1) : (to > from ? 0 : ((uint64_t)from - (uint64_t)to) / (uint64_t)-(int64_t)step + 1); \
			return; } \
		if (sharing()) not_last = share_##T(&from, &to, step); \
		REAL(__kmpc_dispatch_init_##N)(l, g, kind, from, to, step, chunk); } \
	int32_t __kmpc_dispatch_next_##N(void *l, int32_t g, int32_t *last, T *from, T *to, S *step) { \
		if (turn.on) { \
			uint64_t first, end; \
			if (!take_turn(&first, &end)) return turn.on = 0; \
			*from = (T)(turn.base + first * turn.step); *to = (T)(turn.base + end * turn.step); \
			if (step) *step = (S)turn.step; \
			if (last) *last = end == turn.trip - 1; \
			return 1; } \
		int32_t more = REAL(__kmpc_dispatch_next_##N)(l, g, last, from, to, step); \
		if (sharing() && not_last && last) *last = 0; \
		return more; } \
	void __kmpc_for_static_init_##N(void *l, int32_t g, int32_t kind, int32_t *last, T *from, T *to, S *stride, S step, S chunk) { \
		int plain = kind & ~MARKS; \
		met_chunks(plain); \
		if (trying) { \
			uint64_t trip = TRIP(*from, *to, step), n, at = try_loop(trip, &n); const T start = *from; \
			if (last) *last = 0; \
			if (stride) *stride = (S)(trip * (uint64_t)(int64_t)step); \
			*from = start + (T)(at * (uint64_t)(int64_t)step); *to = start + (T)((at + n - 1) * (uint64_t)(int64_t)step); \
			if (!trip) { *from = step > 0; *to = step > 0 ? 0 : 1; } \
			return; } \
		if (sharing()) met(__builtin_return_address(0)); \
		if (rehearsing) { if (plain == STATIC) static_loops++; else other_loops++; } \
		if (number >= 0 && !empty() && plain == CHUNKED) { /* the program steps from chunk to chunk itself, to the end of the whole loop: deal the chunks to the threads of all copies */ \
			__int128 trip = step > 0 ? (*to < *from ? 0 : ((__int128)*to - *from) / step + 1) : (*to > *from ? 0 : ((__int128)*from - *to) / -(__int128)step + 1); \
			if (chunk < 1) chunk = 1; \
			__int128 size = chunk > trip && trip ? trip : chunk; \
			int64_t threads = (int64_t)REAL(omp_get_num_threads)() * copies, me = (int64_t)REAL(omp_get_thread_num)() * copies + number; /* so that copies of different teams still share every chunk once */ \
			__int128 most = sizeof(T) == 4 ? INT32_MAX : INT64_MAX, far = (threads * size + trip) * (step > 0 ? step : -(__int128)step), end = *to > 0 ? (__int128)*to : -(__int128)*to; \
			if (far + end > most) tell("a loop whose chunks do not fit its numbers"); \
			looped = 1; \
			if (last) *last = trip && (trip - 1) / size % threads == me; \
			*from += (T)(me * size * step); *to = *from + (T)((size - 1) * step); *stride = (S)(threads * size * step); \
			return; } \
		if (number >= 0 && plain != STATIC && plain != CHUNKED) tell("a kind of static loop it does not know"); \
		if (piece_of) { /* a stretch of this thread's own, not to be shared out again */ \
			const T bound = *to; int more = share_##T(from, to, step); \
			if (last) *last = !more; \
			if (stride) *stride = (S)(bound - *from); \
			return; } \
		int cut = sharing() ? share_##T(from, to, step) : 0; \
		REAL(__kmpc_for_static_init_##N)(l, g, kind, last, from, to, stride, step, chunk); \
		if (cut && last) *last = 0; }
LOOPS(4, int32_t, int32_t) LOOPS(4u, uint32_t, int32_t) LOOPS(8, int64_t, int64_t) LOOPS(8u, uint64_t, int64_t)

typedef void Fold(void *, void *);
static uint64_t content(const Copy *c) { // of the blocks it freed after its reduction
	uint64_t h = 0;
	for (uint64_t i = c->hello.late; i < c->hello.gone; i++) {
		const size_t *block = freed_by(c, i);
		if (mine((void *)block)) for (size_t k = 0; k < (block[-1] + 7) / 8; k++) h = (h ^ block[k]) * 0x9e3779b97f4a7c15;
	}
	return h;
}
__attribute__((noinline)) static int32_t reduce(int32_t got, int32_t n, void *data, Fold *fold) {
	void **ours = data;
	if (phantom) {
		for (int i = 0; i < copies; i++) {
			char *p = heard[i].data; Chunk k;
			for (uint64_t at = 0;; p += sizeof k + k.size) { memcpy(&k, p, sizeof k); if (++at == heard[i].hello.chunks) break; }
			char *kept = __libc_malloc(k.size);
			memcpy(kept, k.at, k.size); memcpy(k.at, p + sizeof k, k.size);
			const uint64_t was = content(&heard[i]);
			fold(ours, heard[i].values);
			heard[i].taken = memcmp(k.at, p + sizeof k, k.size) || content(&heard[i]) != was;
			memcpy(k.at, kept, k.size);
			__libc_free(kept);
		}
		return got;
	}
	if (got == 2) tell("a reduction by atomics");
	if (got != 1) return got;
	static Fold *rehearsed; // the one the original comes to, which has no iterations either
	if (reductions || n > REDUCTIONS || (rehearsing && rehearsed)) tell("more than one reduction in a region");
	if (rehearsing) rehearsed = fold, folds = 1;
	else if (fold != rehearsed) tell("a reduction that its loops choose");
	char *at = (char *)((uintptr_t)__builtin_frame_address(0) & ~15ul);
	for (int i = 0; i < n; i++)
		if ((char *)ours[i] < at || (char *)ours[i] >= frame)
			tell("a reduction off the main thread's stack, or of an array of its own length");
	size_t size = frame - at;
	if (rehearsing) { // nothing has been done, so the values must be ones that change nothing: the original folds into such
		char *kept = __libc_malloc(size), *top = __builtin_dwarf_cfa(); // all above this function's own frame
		memcpy(kept, at, size);
		fold(ours, ours);
		if (memcmp(kept + (top - at), top, frame - top)) tell("a reduction that counts more than its loops");
		return got;
	}
	reductions = n; reduction_at = at; reduction_size = size;
	reduction = __libc_malloc(size);
	memcpy(reduction, at, size);
	memcpy(values, ours, n * sizeof *values);
	close_up();
	late = gone_n; reduced = 1;
	return got;
}
extern void __kmpc_end_reduce_nowait(void *, int32_t, void *);
int32_t __kmpc_reduce_nowait(void *l, int32_t g, int32_t n, size_t size, void *data, Fold *fold, void *lock) {
	if (trying) return 0;
	int32_t got = REAL(__kmpc_reduce_nowait)(l, g, n, size, data, fold, lock);
	if (!sharing()) return got;
	got = reduce(got, n, data, fold);
	if (number >= 0 && got == 1) { REAL(__kmpc_end_reduce_nowait)(l, g, lock); return 0; } // the original stores it
	return got;
}
