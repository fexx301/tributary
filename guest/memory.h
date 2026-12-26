/* The program's memory. Everything that code of the program, of libstdc++ and of any other library allocates is merged, and what
   libc allocates for it. What libomp, this library and the loader keep for themselves is not: it differs between copies by right. */

extern void *__libc_malloc(size_t); extern void __libc_free(void *); extern void *__libc_calloc(size_t, size_t);
extern void *__libc_realloc(void *, size_t); extern void *__libc_memalign(size_t, size_t);


static int mine(void *p) { return (char *)p >= ARENA && (char *)p < ARENA + PART * (MOST + 1); }

// No two blocks lie on one line of a processor's cache, or threads that write to their own would hold each other up. A block
// begins 16 bytes into a line, after its size. They come 64 bytes apart up to 1 KiB, then four to each doubling. What is freed
// is used again for its size. A copy takes only from its own part, and uses again only what it took there itself, so that no two
// copies give out the same bytes.
enum { SIZES = 16 + 4 * 26 + 1 };
static void *freed[SIZES];
static char *own_from; // in a copy: where what it allocated itself begins
static int size_class(size_t size, size_t *room) {
	if (size <= 1008) { int c = (size + 15) / 64; *room = c * 64ul + 48; return c; }
	if (size <= 1024) size = 1025;
	int top = 63 - __builtin_clzl(size - 1); size_t step = 1ul << (top - 2), steps = (size - 1) / step + 1; // 5 to 8 steps
	*room = steps * step;
	return 16 + 4 * (top - 10) + (int)steps - 5;
}
// The freed blocks of up to 1 KiB are first kept near the thread that freed them: with one list and one lock for all, a program
// that allocates in every iteration would wait there most of its time.
enum { NEAR = 64, SMALL = 16, KEPT = 256 };
static struct { int busy, n[SMALL]; void *freed[SMALL]; } __attribute__((aligned(64))) near[NEAR];
static void *nearby(int c, void *give) { // takes one of this class or keeps one, and says which; NULL if it could not
	static int threads_seen; static __thread int at;
	if (!at) at = 1 + __atomic_fetch_add(&threads_seen, 1, __ATOMIC_RELAXED) % NEAR;
	typeof(near[0]) *of = &near[at - 1];
	if (__atomic_exchange_n(&of->busy, 1, __ATOMIC_ACQUIRE)) return NULL;
	void *got = NULL;
	if (give && of->n[c] < KEPT) memcpy(give, &of->freed[c], sizeof(void *)), of->freed[c] = got = give, of->n[c]++;
	else if (!give && (got = of->freed[c])) memcpy(&of->freed[c], got, sizeof(void *)), memset(got, 0, sizeof(void *)), of->n[c]--;
	__atomic_store_n(&of->busy, 0, __ATOMIC_RELEASE);
	return got;
}
static void *take(size_t size, size_t align) { // new memory is zero; what is used again is not: see calloc
	size_t room = 0; int c = size <= PART ? size_class(size, &room) : SIZES;
	char *at = c < SMALL && align == 16 ? nearby(c, NULL) : NULL;
	if (at) { ((size_t *)at)[-1] = size; return at; }
	pthread_mutex_lock(&arena_lock);
	if (c < SIZES && align == 16 && (at = freed[c]))
		memcpy(&freed[c], at, sizeof(void *)), memset(at, 0, sizeof(void *));
	else if (c < SIZES) {
		at = (char *)((((uintptr_t)ARENA + part * PART + ((used[part] + 63) & ~63ul) + 16) + align - 1) & ~(align - 1));
		if ((size_t)(at - (ARENA + part * PART)) + room > PART) at = NULL; else used[part] = at + room - (ARENA + part * PART);
	}
	pthread_mutex_unlock(&arena_lock);
	if (!at) {
		if (number >= 0) tell("more memory than its part holds");
		off = "it has used up its part of the arena";
		return __libc_memalign(align, size);
	}
	((size_t *)at)[-1] = size;
	return at;
}
static int within(const char *at, const Range *r, int n) {
	for (int i = 0; i < n; i++)
		if (at >= r[i].from && at < r[i].to) return 1;
	return 0;
}
static int is_programs(char *caller) {
	if (!started && earlies < EARLY) early[earlies++] = caller;
	return copies && !within(caller, runtime, runtimes);
}
#define PROGRAMS() is_programs(__builtin_return_address(0))
// What libc allocates is merged if it does so for the program: realpath, open_memstream or hsearch hand it on, and a loop may write
// there. But libomp and this library call libc too, for files and threads that differ between copies. So: who called it?
static _Unwind_Reason_Code past_libc(struct _Unwind_Context *c, void *to) {
	char *at = (char *)_Unwind_GetIP(c), **by = to;
	if (within(at, &libc, 1)) by[1] = at;
	else if (by[1]) { by[0] = at; return _URC_NORMAL_STOP; }
	return _URC_NO_REASON;
}
static int is_merged(char *caller) {
	if (!copies || !within(caller, &libc, 1)) return is_programs(caller);
	char *by[2] = {0};
	_Unwind_Backtrace(past_libc, by);
	return by[0] && !within(by[0], runtime, runtimes);
}
#define MERGED() is_merged(__builtin_return_address(0))
enum { LARGE = 256 * PAGE };
static void *zeroed(char *p, size_t n) { // without touching the pages of a large new piece
	char *from = (char *)UP((uintptr_t)p), *to = (char *)(((uintptr_t)p + n) & ~(uintptr_t)(PAGE - 1));
	if (to < from + LARGE) return memset(p, 0, n); // let_go() did not blank it
	memset(p, 0, from - p); memset(to, 0, p + n - to); // the pages between are new, or were given back
	return p;
}
void *malloc(size_t n) { return MERGED() ? take(n, 16) : __libc_malloc(n); }
void *calloc(size_t a, size_t b) {
	size_t n;
	if (!MERGED()) return __libc_calloc(a, b);
	if (__builtin_mul_overflow(a, b, &n)) {
		errno = ENOMEM;
		return NULL;
	}
	void *got = take(n, 16);
	return got ? zeroed(got, n) : NULL;
}
// What a copy frees of the original's: that frees it when it has merged
enum { GONE = 1 << 20 }; // shortcut: a copy that frees more in one region leaves the rest allocated
static void *gone[GONE]; static uint64_t gone_n, late; // late: how many before its reduction
static size_t closed;        // in a copy: so much of what it allocated itself is not to change any more, nor is anything that is watched: see close_up()
static __thread int reduced; // in a copy, on the thread that has what its loops add up to, once it has
static void blank_out(void *p, size_t least) { // gives back the whole pages in a freed block, if there are so many bytes of them
	size_t room; size_class(((size_t *)p)[-1], &room);
	char *from = (char *)UP((uintptr_t)p), *to = (char *)(((uintptr_t)p + room) & ~(uintptr_t)(PAGE - 1));
	if (to < from + least || to <= from) return;
	if (syscall(SYS_madvise, from, to - from, MADV_DONTNEED) && !closed) memset(from, 0, to - from); // locked, perhaps
}
static void give_back(void) { // all pages in freed blocks: a point would keep them, and copies carry them
	int was = errno;
	pthread_mutex_lock(&arena_lock);
	for (int c = SMALL; c < SIZES; c++)
		for (void *p = freed[c]; p; memcpy(&p, p, sizeof p)) blank_out(p, PAGE);
	pthread_mutex_unlock(&arena_lock);
	errno = was;
}
static void let_go(void *p) {
	size_t size = ((size_t *)p)[-1], room; int was = errno, c = size_class(size, &room);
	// A copy uses again only what it allocated itself: all else the original still has. And what is thrown away after a reduction may be a
	// part of it, the elements of a vector say, which the original has yet to read
	if (number >= 0 && (reduced || !((char *)p >= own_from && (char *)p < ARENA + (part + 1) * PART))) {
		uint64_t n = __atomic_fetch_add(&gone_n, 1, __ATOMIC_RELAXED);
		if (n < GONE) gone[n] = p;
		return;
	}
	if (c < SMALL && nearby(c, p)) return;
	blank_out(p, LARGE); // and often: a program that uses such a block for a moment in each iteration pays for its pages each time
	pthread_mutex_lock(&arena_lock);
	memcpy(p, &freed[c], sizeof(void *)); freed[c] = p;
	pthread_mutex_unlock(&arena_lock);
	errno = was;
}
void free(void *p) { if (mine(p)) let_go(p); else __libc_free(p); }
size_t malloc_usable_size(void *p) { return mine(p) ? ((size_t *)p)[-1] : REAL(malloc_usable_size)(p); }
static void *grow(void *p, size_t n) {
	size_t had = p ? ((size_t *)p)[-1] : 0, room = 0;
	if (p) size_class(had, &room);
	if (p && n && n <= room && n > room / 2) { ((size_t *)p)[-1] = n; return p; }
	if (p && !n) { let_go(p); return NULL; }
	void *to = take(n, 16);
	if (p && to) { memcpy(to, p, had < n ? had : n); let_go(p); }
	return to;
}
static void libcs(void *p, char *caller) { // where such memory is then, only the copy's libc would know
	if (p && number >= 0 && !mine(p) && is_programs(caller)) tell("memory of libc's own made larger inside a region");
}
void *realloc(void *p, size_t n) {
	libcs(p, __builtin_return_address(0));
	return (p ? !mine(p) : !MERGED()) ? __libc_realloc(p, n) : grow(p, n);
}
void *reallocarray(void *p, size_t a, size_t b) {
	size_t n;
	if (__builtin_mul_overflow(a, b, &n)) {
		errno = ENOMEM;
		return NULL;
	}
	libcs(p, __builtin_return_address(0));
	return (p ? !mine(p) : !MERGED()) ? __libc_realloc(p, n) : grow(p, n);
}
#define ALIGNED(a, n) (MERGED() ? take(n, (a) < 16 ? 16 : (a)) : __libc_memalign(a, n))
void *memalign(size_t a, size_t n) { return ALIGNED(a, n); }
void *aligned_alloc(size_t a, size_t n) { return ALIGNED(a, n); }
void *valloc(size_t n) { return ALIGNED(PAGE, n); }
void *pvalloc(size_t n) { return ALIGNED(PAGE, UP(n)); }
// The program's whoever seems to call: libc does not, and a call at the very end of a constructor comes from there
int posix_memalign(void **to, size_t a, size_t n) {
	if (a < sizeof(void *) || a & (a - 1)) return EINVAL;
	if (!started) off = "a library of its allocated before this one started";
	*to = copies ? take(n, a < 16 ? 16 : a) : __libc_memalign(a, n);
	return *to ? 0 : ENOMEM;
}
char *strdup(const char *from) {
	size_t n = strlen(from) + 1;
	char *to = PROGRAMS() ? take(n, 16) : __libc_malloc(n);
	return to ? memcpy(to, from, n) : NULL;
}
char *strndup(const char *from, size_t most) {
	size_t n = strnlen(from, most);
	char *to = PROGRAMS() ? take(n + 1, 16) : __libc_malloc(n + 1);
	if (to) {
		memcpy(to, from, n);
		to[n] = 0;
	}
	return to;
}

static int print_new(char **to, const char *format, va_list given, int programs) {
	va_list again; va_copy(again, given);
	int n = vsnprintf(NULL, 0, format, again);
	va_end(again);
	*to = n < 0 ? NULL : programs ? take(n + 1, 16) : __libc_malloc(n + 1);
	return *to ? vsnprintf(*to, n + 1, format, given) : -1;
}
int vasprintf(char **to, const char *format, va_list given) { return print_new(to, format, given, PROGRAMS()); }
int __vasprintf_chk(char **to, int flag, const char *format, va_list given) { return print_new(to, format, given, PROGRAMS()); }
int asprintf(char **to, const char *format, ...) {
	va_list v;
	va_start(v, format);
	int n = print_new(to, format, v, PROGRAMS());
	va_end(v);
	return n;
}
int __asprintf_chk(char **to, int flag, const char *format, ...) {
	va_list v;
	va_start(v, format);
	int n = print_new(to, format, v, PROGRAMS());
	va_end(v);
	return n;
}
static ssize_t line_of(char **line, size_t *room, int end, FILE *f, int programs) {
	size_t n = 0; int c;
	if (!line || !room) { errno = EINVAL; return -1; }
	if (!*line) *room = 0;
	flockfile(f);
	while ((c = getc_unlocked(f)) != EOF) {
		if (n + 2 > *room) {
			size_t more = *room < 60 ? 120 : *room * 2;
			char *to = *line && !mine(*line) ? __libc_realloc(*line, more)
				: programs || mine(*line)    ? grow(*line, more)
											 : __libc_malloc(more);
			if (!to) { funlockfile(f); return -1; }
			*line = to; *room = more;
		}
		(*line)[n++] = c;
		if (c == end) break;
	}
	funlockfile(f);
	if (!n) return -1;
	(*line)[n] = 0;
	return n;
}
ssize_t getdelim(char **line, size_t *room, int end, FILE *f) { return line_of(line, room, end, f, PROGRAMS()); }
ssize_t __getdelim(char **line, size_t *room, int end, FILE *f) { return line_of(line, room, end, f, PROGRAMS()); }
ssize_t getline(char **line, size_t *room, FILE *f) { return line_of(line, room, '\n', f, PROGRAMS()); }

static void add_map(char *from, char *to) {
	if (from >= to) return;
	if (maps == MAPS)
		off = "more mappings than it follows";
	else
		map[maps++] = (Range){from, to};
}
static void forget(char *from, char *to) {
	for (int i = 0; i < maps; i++) if (map[i].from < to && map[i].to > from) {
		Range was = map[i];
		map[i--] = map[--maps];
		add_map(was.from, from < was.from ? was.from : from);
		add_map(to > was.to ? was.to : to, was.to);
	}
}
static int shares; // it has mapped something shared, if only to read
void *mmap(void *at, size_t size, int prot, int flags, int f, off_t offset) {
	int programs = PROGRAMS();
	if (programs && number >= 0) tell("memory mapped inside a region");
	void *got = (void *)syscall(SYS_mmap, at, size, prot, flags, f, offset);
	if (got != MAP_FAILED && programs) {
		pthread_mutex_lock(&arena_lock);
		forget(got, (char *)got + UP(size));
		if ((flags & MAP_TYPE) != MAP_PRIVATE) shares = 1;
		if ((prot & PROT_WRITE) && (flags & MAP_TYPE) != MAP_PRIVATE) off = "it shares mapped memory";
		else if ((prot & PROT_WRITE) && (prot & PROT_EXEC)) off = "it writes code";
		else if (prot & PROT_WRITE) add_map(got, (char *)got + UP(size));
		pthread_mutex_unlock(&arena_lock);
	}
	return got;
}
void *mmap64(void *, size_t, int, int, int, off_t) __attribute__((alias("mmap")));
static int failed(int how) { // then the kernel has done nothing, or a part: what was noted of that memory may be wrong
	if (how && copies) off = "a call of its about memory failed";
	return how;
}
int munmap(void *at, size_t size) {
	if (PROGRAMS()) {
		if (number >= 0) tell("memory unmapped inside a region");
		pthread_mutex_lock(&arena_lock); forget(at, (char *)at + UP(size)); pthread_mutex_unlock(&arena_lock);
	}
	return failed(syscall(SYS_munmap, at, size));
}
int madvise(void *at, size_t size, int how) { // these empty pages without a write to see
	if (number >= 0 && PROGRAMS() && (how == MADV_DONTNEED || how == MADV_FREE || how == MADV_REMOVE))
		tell("memory emptied inside a region");
	return syscall(SYS_madvise, at, size, how);
}
int mprotect(void *at, size_t size, int prot) {
	if (copies) { // as with posix_memalign
		if (number >= 0) tell("memory protected inside a region");
		if ((prot & PROT_WRITE) && (prot & PROT_EXEC)) off = "it writes code";
		// Shortcut: the range may be watched in part only
		if (mine(at) || within(at, image, images)) {
			if (!(prot & PROT_WRITE) || size > PAGE) off = "it changes the protection of its memory";
		} else if ((prot & PROT_WRITE) && shares)
			off = "it shares mapped memory";
		else { // what cannot be written is not followed: it may be a guard, or code
			pthread_mutex_lock(&arena_lock);
			forget(at, (char *)at + UP(size));
			if (prot & PROT_WRITE) add_map(at, (char *)at + UP(size));
			pthread_mutex_unlock(&arena_lock);
		}
	}
	return failed(syscall(SYS_mprotect, at, size, prot));
}
