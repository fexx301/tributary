// Runs the parallel loops of a program built with Clang's OpenMP on copies of its machine, and merges what they wrote.
// LD_PRELOAD it beside the program's own libomp, which still runs each copy's share on all of that copy's processors.
// Set LD_BIND_NOW=1 too: a function linked at its first call would look like something the region wrote.
//
//   TRIBUTARY=2                     copies to make of the machine
//   TRIBUTARY_SERVICE=10.64.255.200 the host service. "fork" makes copies of the process instead, to test the merge
//   TRIBUTARY_WORD=4                two copies may change the two halves of 8 bytes: only for a program that changes no
//                                   8-byte number from several threads. Without it, 4-byte numbers side by side can collide
//   TRIBUTARY_LOST=3000             ms without a sign of life after which a copy is started again, from the same point
//   TRIBUTARY_LIMIT=900             seconds after which the original stops waiting and runs the region itself
//   TRIBUTARY_ALWAYS=1              forks for each region. Without it, one that turned out not to be worth a fork runs at home
//   TRIBUTARY_STATS=1               a line for each region on standard error
//
// The original waits while the copies run, so its memory is what they all started from. Each copy sends the pages it wrote.
// The original finds the 8-byte words each one changed. If no word was changed by two, all of it is applied; else nothing
// is, and the region runs here as if this library were not there.
//
// The rule for everything else: what the library cannot vouch for runs at home. A copy first rehearses its region on one
// thread with no iterations, and answers only if that wrote nothing: so all a region does is in its loops. It works under a
// filter that lets through the system calls of a computation and no other, so no file, socket or process is touched. Locks,
// barriers, single and master parts, tasks, regions in regions and the like are refused as they are met, and a program with
// threads of its own, thread-local variables or shared mappings is left alone from the start.
//
// Not seen: atomics that read in one iteration what another writes, where the outcome depends on it, other than by both
// changing the same word, and one that ends with the value it began with; a number of more than 8 bytes changed by atomics; and what a region writes into memory that a
// function of libc allocated for itself, other than malloc's family, strdup, asprintf and getline. A sum of floating-point
// numbers is folded in the order of the copies, which may round differently from libomp's order, as that may from run to run.
// A program must be right with any number of threads, as OpenMP programs are to be: one that is only with OMP_NUM_THREADS=1,
// where an iteration can go on from the one before, is not here. Only one such program should run on a machine: a copy stops
// what else was running as soon as it is awake, but not before.
//
// A copy says every 300 ms that it lives. One that stops, with its machine, its server or the network, is started again
// elsewhere: the original has not changed and deals it the same iterations, so the new one does the very same. The first
// whole answer for a number counts.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <link.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <malloc.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <semaphore.h>
#include <signal.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/shm.h>
#include <sys/wait.h>
#include <threads.h>
#include <ucontext.h>
#include "machine.h"

enum { MOST = 16, PORT = 7001, PAGE = 4096, REDUCTIONS = 64, IMAGES = 64, MAPS = 256, EARLY = 64, RUNTIMES = 24, SIGNALS = 64 };
#define ARENA ((char *)0x200000000000) // the program's own allocations: part 0 is the original's, part n+1 copy n's
#define PART (64ul << 30)
#define UP(n) (((n) + PAGE - 1) & ~(size_t)(PAGE - 1))

typedef void Micro(int32_t *, int32_t *, ...);
enum { ANSWERS, LIVES, WANTS }; // what a copy calls the original for
typedef struct { uint32_t number, pid, refused, reductions, what; uint64_t secret, chunks, bytes, used, said; double worked; char who[104], why[64]; } Hello;
typedef struct { char *at; size_t size; } Chunk; // then its bytes. The last one is the stack at the reduction, if there was one
enum { WAITED_FOR, SENDING, HERE, BROKE_OFF };
enum { REFUSED = 2, UNKNOWN = 3 }; // how a trial ends that has no time to tell
typedef struct {
	Hello hello; char *data; char *values[REDUCTIONS]; double back, merged; int socket; pthread_t thread;
	int state;             // the thread that hears its answer sets the last two
	int pulse, tries;      // the connection it says it lives on, or -1; how often it was started
	double started, last;  // when it was asked for, and the last sign of life
} Copy;
typedef struct { char *from, *to; } Range;

static int copies, local, stats, port = PORT, word = 8;
static const char *off;                 // why the library leaves this program alone, once it does
static int number = -1, in_region, phantom, rehearsing, trying; // number: in a copy, its own
static volatile int looped;
static char *frame, *stack_top;         // the program's frames on the main thread's stack
static Range image[IMAGES], runtime[RUNTIMES], cxx, map[MAPS]; // written data of the program and its libraries; the code of what runs it; of libstdc++; what the program mapped
static int images, runtimes, maps;
static unsigned long long loaded;       // how many objects the loader had loaded by then
static char *early[EARLY]; static int earlies, started; // who allocated before this library started
static size_t used[MOST + 1], used_before[MOST + 1];
static int part;
static pthread_mutex_t arena_lock = PTHREAD_MUTEX_INITIALIZER;
static struct sockaddr_in original;
static int door = -1, regions, round_number; // round_number: names a fork to the host service, new for each region of each program
static Copy *heard;                     // in the original, while it folds a reduction
static int pushed, bound;               // a num_threads or proc_bind clause the program gave for its next region

#define REAL(name) ({ static __typeof__(&name) real; if (!real) real = (__typeof__(&name))dlsym(RTLD_NEXT, #name); real; })
#define note(...) do { if (stats) fprintf(stderr, "tributary: " __VA_ARGS__); } while (0)

static _Noreturn void tell(const char *refused);

/* The program's memory. Everything that code of the program, of libstdc++ and of any other library allocates is merged.
   What libc, libomp and this library keep for themselves is not: it differs between copies by right. */

extern void *__libc_malloc(size_t); extern void __libc_free(void *); extern void *__libc_calloc(size_t, size_t);
extern void *__libc_realloc(void *, size_t); extern void *__libc_memalign(size_t, size_t);

// Who calls is told by the return address, so none of these may be inlined into this file's own functions.
#pragma clang attribute push(__attribute__((noinline)), apply_to = function)

static int mine(void *p) { return (char *)p >= ARENA && (char *)p < ARENA + PART * (MOST + 1); }

// No two blocks lie on one line of a processor's cache, or threads that write to their own would hold each other up. A block
// begins 16 bytes into a line, after its size. They come 64 bytes apart up to 1 KiB, then four to each doubling. What the original frees is used again for
// its size; a copy only takes what is new, from its own part, so that no two copies give out the same bytes.
enum { SIZES = 16 + 4 * 26 + 1 };
static void *freed[SIZES];
static int size_class(size_t size, size_t *room) {
	if (size <= 1008) { int c = (size + 15) / 64; *room = c * 64ul + 48; return c; }
	if (size <= 1024) size = 1025;
	int top = 63 - __builtin_clzl(size - 1); size_t step = 1ul << (top - 2), steps = (size - 1) / step + 1; // 5 to 8 steps
	*room = steps * step;
	return 16 + 4 * (top - 10) + (int)steps - 5;
}
static void *take(size_t size, size_t align) { // new memory is zero; what is used again is not: see calloc
	size_t room = 0; int c = size <= PART ? size_class(size, &room) : SIZES;
	char *at = NULL;
	pthread_mutex_lock(&arena_lock);
	if (number < 0 && c < SIZES && align == 16 && (at = freed[c])) memcpy(&freed[c], at, sizeof(void *)), memset(at, 0, sizeof(void *));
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
static int within(const char *at, const Range *r, int n) { for (int i = 0; i < n; i++) if (at >= r[i].from && at < r[i].to) return 1; return 0; }
static int is_programs(char *caller) {
	if (!started && earlies < EARLY) early[earlies++] = caller;
	return copies && !within(caller, runtime, runtimes);
}
#define PROGRAMS() is_programs(__builtin_return_address(0))
static void *zeroed(char *p, size_t n) { // without touching the pages of a large new piece
	char *from = (char *)UP((uintptr_t)p), *to = (char *)(((uintptr_t)p + n) & ~(uintptr_t)(PAGE - 1));
	if (to < from + 16 * PAGE) return memset(p, 0, n); // let_go() gave none back
	memset(p, 0, from - p); memset(to, 0, p + n - to); // the pages between are new, or were given back
	return p;
}
void *malloc(size_t n) { return PROGRAMS() ? take(n, 16) : __libc_malloc(n); }
void *calloc(size_t a, size_t b) { size_t n; if (!PROGRAMS()) return __libc_calloc(a, b); if (__builtin_mul_overflow(a, b, &n)) { errno = ENOMEM; return NULL; } void *got = take(n, 16); return number < 0 ? zeroed(got, n) : got; }
static void let_go(void *p) { // large pieces give their pages back too: a point would keep them, and copies carry them
	size_t size = ((size_t *)p)[-1], room; int was = errno, c = size_class(size, &room);
	char *from = (char *)UP((uintptr_t)p), *to = (char *)(((uintptr_t)p + room) & ~(uintptr_t)(PAGE - 1));
	if (number >= 0) return; // a copy's own end with it, and the original's are not the copy's to free
	if (to >= from + 16 * PAGE) syscall(SYS_madvise, from, to - from, MADV_DONTNEED);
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
void *realloc(void *p, size_t n) { return (p ? !mine(p) : !PROGRAMS()) ? __libc_realloc(p, n) : grow(p, n); }
void *reallocarray(void *p, size_t a, size_t b) { size_t n; if (__builtin_mul_overflow(a, b, &n)) { errno = ENOMEM; return NULL; } return (p ? !mine(p) : !PROGRAMS()) ? __libc_realloc(p, n) : grow(p, n); }
#define ALIGNED(a, n) (PROGRAMS() ? take(n, (a) < 16 ? 16 : (a)) : __libc_memalign(a, n))
void *memalign(size_t a, size_t n) { return ALIGNED(a, n); }
void *aligned_alloc(size_t a, size_t n) { return ALIGNED(a, n); }
void *valloc(size_t n) { return ALIGNED(PAGE, n); }
void *pvalloc(size_t n) { return ALIGNED(PAGE, UP(n)); }
int posix_memalign(void **to, size_t a, size_t n) { // the program's whoever seems to call: libc does not, and a call at the very end of a constructor comes from there
	if (a < sizeof(void *) || a & (a - 1)) return EINVAL;
	if (!started) off = "a library of its allocated before this one started";
	*to = copies ? take(n, a < 16 ? 16 : a) : __libc_memalign(a, n);
	return *to ? 0 : ENOMEM;
}
char *strdup(const char *from) { size_t n = strlen(from) + 1; char *to = PROGRAMS() ? take(n, 16) : __libc_malloc(n); return to ? memcpy(to, from, n) : NULL; }
char *strndup(const char *from, size_t most) { size_t n = strnlen(from, most); char *to = PROGRAMS() ? take(n + 1, 16) : __libc_malloc(n + 1); if (to) { memcpy(to, from, n); to[n] = 0; } return to; }

static int print_new(char **to, const char *format, va_list given, int programs) {
	va_list again; va_copy(again, given);
	int n = vsnprintf(NULL, 0, format, again);
	va_end(again);
	*to = n < 0 ? NULL : programs ? take(n + 1, 16) : __libc_malloc(n + 1);
	return *to ? vsnprintf(*to, n + 1, format, given) : -1;
}
int vasprintf(char **to, const char *format, va_list given) { return print_new(to, format, given, PROGRAMS()); }
int __vasprintf_chk(char **to, int flag, const char *format, va_list given) { return print_new(to, format, given, PROGRAMS()); }
int asprintf(char **to, const char *format, ...) { va_list v; va_start(v, format); int n = print_new(to, format, v, PROGRAMS()); va_end(v); return n; }
int __asprintf_chk(char **to, int flag, const char *format, ...) { va_list v; va_start(v, format); int n = print_new(to, format, v, PROGRAMS()); va_end(v); return n; }
static ssize_t line_of(char **line, size_t *room, int end, FILE *f, int programs) {
	size_t n = 0; int c;
	if (!line || !room) { errno = EINVAL; return -1; }
	if (!*line) *room = 0;
	flockfile(f);
	while ((c = getc_unlocked(f)) != EOF) {
		if (n + 2 > *room) {
			size_t more = *room < 60 ? 120 : *room * 2;
			char *to = *line && !mine(*line) ? __libc_realloc(*line, more) : programs || mine(*line) ? grow(*line, more) : __libc_malloc(more);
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

static void add_map(char *from, char *to) { if (from >= to) return; if (maps == MAPS) off = "more mappings than it follows"; else map[maps++] = (Range){from, to}; }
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
int munmap(void *at, size_t size) {
	if (PROGRAMS()) {
		if (number >= 0) tell("memory unmapped inside a region");
		pthread_mutex_lock(&arena_lock); forget(at, (char *)at + UP(size)); pthread_mutex_unlock(&arena_lock);
	}
	return syscall(SYS_munmap, at, size);
}
int madvise(void *at, size_t size, int how) { // these empty pages without a write to see
	if (number >= 0 && PROGRAMS() && (how == MADV_DONTNEED || how == MADV_FREE || how == MADV_REMOVE)) tell("memory emptied inside a region");
	return syscall(SYS_madvise, at, size, how);
}
int mprotect(void *at, size_t size, int prot) {
	if (copies) { // as with posix_memalign
		if (number >= 0) tell("memory protected inside a region");
		if ((prot & PROT_WRITE) && (prot & PROT_EXEC)) off = "it writes code";
		if (mine(at) || within(at, image, images)) { if (!(prot & PROT_WRITE) || size > PAGE) off = "it changes the protection of its memory"; } // shortcut: the range may be watched in part only
		else if ((prot & PROT_WRITE) && shares) off = "it shares mapped memory";
		else { // what cannot be written is not followed: it may be a guard, or code
			pthread_mutex_lock(&arena_lock); forget(at, (char *)at + UP(size)); if (prot & PROT_WRITE) add_map(at, (char *)at + UP(size)); pthread_mutex_unlock(&arena_lock);
		}
	}
	return syscall(SYS_mprotect, at, size, prot);
}

/* What the program is made of, and what in it the library cannot follow. */

static int look(struct dl_phdr_info *info, size_t size, void *unused) { // each object that is loaded, the program first
	static const char *const those[] = {"libc.so", "ld-linux", "libomp.so", "tributary.so", "libgcc_s.so", "libpthread.so", "libdl.so", "linux-vdso.so"};
	const char *name = strrchr(info->dlpi_name, '/');
	name = name ? name + 1 : info->dlpi_name;
	int is_runtime = 0, is_cxx = !strncmp(name, "libstdc++", 9);
	loaded = info->dlpi_adds;
	if (*info->dlpi_name) for (size_t i = 0; i < sizeof those / sizeof *those; i++) is_runtime |= !strncmp(name, those[i], strlen(those[i]));
	is_runtime |= !strcmp(name, "loader"); // ld-linux by the name our images give it
	uintptr_t fixed = 0;
	for (int i = 0; i < info->dlpi_phnum; i++) if (info->dlpi_phdr[i].p_type == PT_GNU_RELRO) fixed = info->dlpi_addr + info->dlpi_phdr[i].p_vaddr + info->dlpi_phdr[i].p_memsz;
	for (int i = 0; i < info->dlpi_phnum; i++) {
		const ElfW(Phdr) *p = &info->dlpi_phdr[i];
		uintptr_t from = info->dlpi_addr + p->p_vaddr, to = from + p->p_memsz;
		if (p->p_type == PT_TLS && p->p_memsz && !is_runtime && !is_cxx) off = "it has thread-local variables";
		if (p->p_type != PT_LOAD) continue;
		if (is_runtime) {
			if (!(p->p_flags & PF_X)) continue;
			if (runtimes == RUNTIMES) off = "it is run by more than the library knows"; else runtime[runtimes++] = (Range){(char *)from, (char *)to};
			continue;
		}
		if (is_cxx && (p->p_flags & PF_X)) cxx = (Range){(char *)from, (char *)to};
		if (!(p->p_flags & PF_W)) continue;
		if (from < fixed && fixed <= to) from = fixed; // read-only once it is linked
		from &= ~(uintptr_t)(PAGE - 1); to = UP(to);
		if (from >= to) continue;
		if (images == IMAGES) off = "it has more libraries than it follows"; else image[images++] = (Range){(char *)from, (char *)to};
	}
	return 0;
}
static int count_loaded(struct dl_phdr_info *info, size_t size, void *to) { *(unsigned long long *)to = info->dlpi_adds; return 1; }

extern void *__libc_stack_end;

__attribute__((constructor)) static void start(void) {
	const char *n = getenv("TRIBUTARY"), *at = getenv("TRIBUTARY_SERVICE");
	int wanted = n ? atoi(n) : 0, by_cxx = 0;
	started = 1;
	if (wanted < 1 || wanted > MOST) return;
	stats = getenv("TRIBUTARY_STATS") != NULL;
	service = at ? at : "10.64.255.200";
	local = !strcmp(service, "fork");
	if (getenv("TRIBUTARY_WORD") && atoi(getenv("TRIBUTARY_WORD")) == 4) word = 4;
	stack_top = __libc_stack_end;
	FILE *all = fopen("/proc/self/maps", "re"); char line[512]; unsigned long from, to;
	while (all && fgets(line, sizeof line, all)) if (sscanf(line, "%lx-%lx", &from, &to) == 2 && (char *)from <= stack_top && stack_top < (char *)to) { stack_top = (char *)to; break; } // the program's arguments lie above
	if (all) fclose(all);
	dl_iterate_phdr(look, NULL);
	// Constructors of the program's libraries run before this one. libstdc++ allocates once for itself; more is for one of them.
	for (int i = 0; i < earlies; i++) if (!within(early[i], runtime, runtimes) && !(within(early[i], &cxx, 1) && !by_cxx++)) off = "a library of its allocated before this one started";
	if (earlies == EARLY) off = "a library of its allocated before this one started";
	if (sysconf(_SC_PAGESIZE) != PAGE) off = "pages are not of 4 KiB here";
	if ((void *)syscall(SYS_mmap, ARENA, PART * (MOST + 1), PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED_NOREPLACE, -1, 0) != ARENA) { fprintf(stderr, "tributary: off: no room for its arena\n"); return; }
	setenv("KMP_FORCE_REDUCTION", "tree", 1); // one thread of a copy then ends up with all of that copy's values
	copies = wanted; // from here on, what the program allocates is in the arena
	char body[16];
	if (!local && !off) ask("/soon", body, sizeof body); // has the machine's memory saved once now, so that the first region's point holds only what changed since
}

/* In a copy: which pages were written. */

enum { TRACKED = IMAGES + MAPS + MOST + 1 };
static uint8_t *written[TRACKED]; // a byte for each page of each tracked range
static Range tracked[TRACKED];
static int tracking;
static struct sigaction before;

// Opens the page that is written, and more behind it the longer the run of written pages before it is, up to 1 MiB: a fault
// costs more than a page sent for nothing, which changes nothing in the merge. Linux gives a process 65530 separate pieces of
// memory, so one that writes here and there gets 256 KiB at a time before it runs out.
static void fault(int sig, siginfo_t *info, void *context) {
	static int faults;
	char *at = info->si_addr;
	for (int i = 0; i < tracking; i++) if (at >= tracked[i].from && at < tracked[i].to) {
		size_t page = (at - tracked[i].from) / PAGE, all = (tracked[i].to - tracked[i].from) / PAGE, n = 1;
		while (n < 256 && n <= page && written[i][page - n]) n *= 2;
		if (__atomic_add_fetch(&faults, 1, __ATOMIC_RELAXED) > 20000 && n < 64) page &= ~63ul, n = 64;
		if (n > all - page) n = all - page;
		memset(written[i] + page, 1, n);
		if (!sys(SYS_mprotect, (long)(tracked[i].from + page * PAGE), n * PAGE, PROT_READ | PROT_WRITE, 0, 0, 0)) return;
	}
	if (number >= 0) tell("a fault inside a region"); // the program's own: let it happen at home
	sigaction(SIGSEGV, &before, NULL);
}

static void track(void) {
	struct sigaction now = {.sa_sigaction = fault, .sa_flags = SA_SIGINFO | SA_NODEFER};
	sigaction(SIGSEGV, &now, &before);
	used[part] = UP(used[part]); // what this copy allocates begins on a page that is not watched
	for (int i = 0; i < images; i++) tracked[tracking++] = image[i];
	for (int i = 0; i < maps; i++) tracked[tracking++] = map[i];
	for (int i = 0; i <= MOST; i++) if ((used_before[i] = used[i])) tracked[tracking++] = (Range){ARENA + i * PART, ARENA + i * PART + UP(used[i])}; // what earlier copies allocated is anyone's to write now
	for (int i = 0; i < tracking; i++) {
		written[i] = __libc_calloc((tracked[i].to - tracked[i].from) / PAGE, 1);
		if (!written[i] || syscall(SYS_mprotect, tracked[i].from, tracked[i].to - tracked[i].from, PROT_READ)) tell("memory it cannot watch");
	}
}

/* In a copy: what it says, and that it does nothing else. */

static int said_out = -1, said_err = -1;
static uint64_t files_before;
extern FILE *_IO_list_all;

static uint64_t files(void) { // changes when an open FILE is read, written or opened, buffered or not
	uint64_t h = 0;
	for (FILE *f = _IO_list_all; f; f = f->_chain) if (f != stdout && f != stderr)
		h = (h ^ (uintptr_t)f ^ (uintptr_t)f->_IO_read_ptr << 7 ^ (uintptr_t)f->_IO_write_ptr << 13 ^ (uint64_t)f->_flags << 40) * 0x9e3779b97f4a7c15;
	return h;
}

static void trapped(int sig, siginfo_t *info, void *context) {
	static char text[64];
	snprintf(text, sizeof text, "system call %d inside a region", info->si_syscall);
	tell(text);
}

static int shut_in(void) { // the calls a computation makes, and libomp and malloc for it, and no other: else SIGSYS. This library's own are let through
	static const int let[] = {SYS_futex, SYS_sched_yield, SYS_nanosleep, SYS_clock_nanosleep, SYS_clock_gettime, SYS_clock_getres, SYS_gettimeofday, SYS_getpid, SYS_gettid,
		SYS_sched_getaffinity, SYS_sched_setaffinity, SYS_getcpu, SYS_mmap, SYS_munmap, SYS_mprotect, SYS_madvise, SYS_mremap, SYS_brk, SYS_rt_sigprocmask, SYS_rt_sigreturn, SYS_sigaltstack,
		SYS_clone, SYS_clone3, SYS_set_robust_list, SYS_rseq, SYS_exit, SYS_restart_syscall, SYS_membarrier};
	static const int let_out[] = {SYS_write, SYS_writev, SYS_lseek, SYS_fstat, SYS_newfstatat, SYS_ioctl}; // to standard output and error, which are kept
	enum { N = sizeof let / sizeof *let, M = sizeof let_out / sizeof *let_out };
	struct sock_filter f[2 * N + 2 * M + 20]; int n = 0;
	Range own = {0};
	for (int i = 0; i < runtimes; i++) if (within((char *)shut_in, &runtime[i], 1)) own = runtime[i];
	uint64_t from = (uintptr_t)own.from, to = (uintptr_t)own.to;
	if (!from || from >> 32 != to >> 32) return 0;
#define DO(...) f[n++] = (struct sock_filter)__VA_ARGS__
#define LOAD(field) DO(BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, field)))
#define PASS DO(BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW))
#define STOP DO(BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_TRAP))
	f[n++] = (struct sock_filter)BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, instruction_pointer) + 4);
	DO(BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, from >> 32, 0, 4));
	LOAD(instruction_pointer);
	DO(BPF_JUMP(BPF_JMP | BPF_JGE | BPF_K, (uint32_t)from, 0, 2));
	DO(BPF_JUMP(BPF_JMP | BPF_JGE | BPF_K, (uint32_t)to, 1, 0));
	PASS;
	LOAD(nr);
	for (int i = 0; i < N; i++) { DO(BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, let[i], 0, 1)); PASS; }
	for (int i = 0; i < M; i++) DO(BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, let_out[i], M - i, 0));
	STOP;
	LOAD(args[0]);
	DO(BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, 1, 1, 0));
	DO(BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, 2, 0, 1));
	PASS;
	STOP;
	struct sock_fprog program = {n, f};
	struct sigaction act = {.sa_sigaction = trapped, .sa_flags = SA_SIGINFO | SA_NODEFER};
	sigaction(SIGSYS, &act, NULL);
	if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)) return 0;
	for (int tries = 0; tries < 100; tries++, usleep(2000)) if (!syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC, &program)) return 1; // the kernel may have no room for a filter just now
	return 0;
}

static void listen_in(void) {
	said_out = memfd_create("out", MFD_CLOEXEC); said_err = memfd_create("err", MFD_CLOEXEC);
	if (said_out < 0 || said_err < 0 || dup2(said_out, 1) < 0 || dup2(said_err, 2) < 0) tell("no way to keep what it says");
	files_before = files();
}

/* From a copy to the original. */

static uint64_t secret;
static double began, waited; // when the copy's own work did, and the ms since that it waited to be dealt more

static void *live(void *unused) {
	Hello hello = {.number = number, .pid = getpid(), .secret = secret, .what = LIVES};
	double reached = now();
	for (int s;; hang_up(s), usleep(50000)) {
		while ((s = dial(&original, 2000)) < 0) {
			if (local && sys(SYS_getppid, 0, 0, 0, 0, 0, 0) == 1) sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
			if (!local && now() - reached > 30000) { // the program was ended, or its machine; if not, it has long given this number to another
				char path[64], body[16];
				snprintf(path, sizeof path, "/alone?round=%d", round_number);
				ask(path, body, sizeof body);
				usleep(1000000);
			}
			usleep(50000);
		}
		reached = now();
		if (all(s, &hello, sizeof hello, 1)) while (all(s, "l", 1, 1)) { reached = now(); usleep(300000); }
	}
	return unused;
}

static char *reduction, *reduction_at, *values[REDUCTIONS]; static size_t reduction_size; static int reductions;

static int put(int s, void *at, size_t size) { Chunk c = {at, size}; return all(s, &c, sizeof c, 1) && all(s, at, size, 1); }

static _Noreturn void tell(const char *refused) { // sends what this copy did, or why it did not, and ends it
	static pthread_mutex_t once = PTHREAD_MUTEX_INITIALIZER;
	static __thread int telling;
	if (trying) sys(SYS_exit_group, REFUSED, 0, 0, 0, 0, 0);
	if (telling++) sys(SYS_exit_group, 1, 0, 0, 0, 0, 0); // it went wrong in here: the original hears nothing, and in the end runs the region itself
	pthread_mutex_lock(&once);
	if (!refused) {
		if (files() != files_before) refused = "a file used inside a region";
		else {
			fflush(stdout); fflush(stderr);
			if (sys(SYS_lseek, said_out, 0, SEEK_END, 0, 0, 0) > 0) refused = "standard output written inside a region";
		}
	}
	Hello hello = {.number = number, .pid = getpid(), .refused = refused != NULL, .reductions = reductions, .secret = secret};
	snprintf(hello.who, sizeof hello.who, "%s", who);
	snprintf(hello.why, sizeof hello.why, "%s", refused ? refused : "");
	char *new_from = ARENA + part * PART + UP(used_before[part]), *new_to = ARENA + part * PART + ((used[part] + 7) & ~7ul);
	size_t frames = (stack_top - frame) & ~7ul, new = new_to > new_from ? new_to - new_from : 0;
#define EACH(run) for (int i = 0; i < tracking; i++) for (char *p = tracked[i].from; p < tracked[i].to;) { char *q = p; while (q < tracked[i].to && written[i][(q - tracked[i].from) / PAGE]) q += PAGE; if (q > p) run; p = q > p ? q : p + PAGE; }
	off_t said = 0;
	char *text = NULL;
	if (!refused) {
		hello.used = (used[part] + 7) & ~7ul;
		hello.worked = now() - began - waited;
		EACH((hello.chunks++, hello.bytes += q - p))
		hello.chunks += 1 + (new > 0) + (reduction != NULL);
		hello.bytes += frames + new + reduction_size;
		said = sys(SYS_lseek, said_err, 0, SEEK_END, 0, 0, 0);
		if (said > 0 && (long)(text = (char *)sys(SYS_mmap, 0, said, PROT_READ, MAP_SHARED, said_err, 0)) > 0) hello.said = said;
	}
	for (int s;; hang_up(s), usleep(20000)) {
		while ((s = dial(&original, 20000)) < 0) { if (local && sys(SYS_getppid, 0, 0, 0, 0, 0, 0) == 1) sys(SYS_exit_group, 0, 0, 0, 0, 0, 0); usleep(3000); }
		char heard;
		int ok = all(s, &hello, sizeof hello, 1) && all(s, values, sizeof values, 1);
		if (!refused) {
			EACH(ok = ok && put(s, p, q - p))
			ok = ok && put(s, frame, frames) && (!new || put(s, new_from, new));
			Chunk c = {reduction_at, reduction_size};
			if (reduction) ok = ok && all(s, &c, sizeof c, 1) && all(s, reduction, reduction_size, 1);
			if (hello.said) ok = ok && all(s, text, hello.said, 1);
		}
		if (ok && all(s, &heard, 1, 0)) break;
	}
	if (local) sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
	for (;;) usleep(1000000);
}

/* A loop with a dynamic or a guided schedule is dealt out by the original, piece by piece, so that a copy which is quicker or
   began sooner does more of it. What a number was given is kept: a copy that takes a lost one's place asks the same questions
   and gets the same answers, so its iterations are the lost one's, and nobody else's. */

extern int omp_get_num_threads(void), omp_get_max_threads(void), omp_get_num_teams(void);
extern void __kmpc_for_static_fini(void *, int32_t);
enum { DEALT = 64 }; // loops of this kind in one region
typedef struct { uint32_t loop, nth; uint64_t trip, least, chunk; } Want; // a copy's nth question about a loop
typedef struct { uint64_t first, count; } Deal;                    // count 0: nothing is left
static struct { uint32_t copy, loop; Deal deal; } *given;
static size_t givens, given_room;
static uint64_t dealt[DEALT];

static void deal(int s, uint32_t copy) { // in the original
	Want w; Deal d = {0};
	if (!all(s, &w, sizeof w, 0) || w.loop >= DEALT) return;
	uint32_t nth = w.nth;
	for (size_t i = 0; i < givens; i++) if (given[i].copy == copy && given[i].loop == w.loop && !nth--) { all(s, &given[i].deal, sizeof d, 1); return; }
	if (givens == given_room) {
		void *more = __libc_realloc(given, (given_room * 2 + 256) * sizeof *given);
		if (!more) return; // it asks again
		given = more; given_room = given_room * 2 + 256;
	}
	uint64_t left = w.trip - dealt[w.loop], n = left / (2 * copies); // less and less, so that all end at about the same time
	if (n < w.least) n = w.least;
	uint64_t unit = w.chunk; // the iterations of a chunk are one thread's, in order
	if (w.trip >= 512ul * copies) while (unit & 7) unit *= 2; // as cut() does
	n = (n + unit - 1) / unit * unit;
	d = (Deal){dealt[w.loop], n < left ? n : left};
	dealt[w.loop] += d.count;
	given[givens].copy = copy; given[givens].loop = w.loop; given[givens++].deal = d;
	all(s, &d, sizeof d, 1);
}

typedef struct { uint32_t asked; int over; uint64_t at, to; } Pile; // in a copy: what it has of a loop and has not begun
static Pile pile[DEALT];
static pthread_mutex_t pile_lock = PTHREAD_MUTEX_INITIALIZER;
static __thread uint32_t loops_met;
static __thread struct { int on, guided; uint32_t loop; uint64_t trip, chunk, at, to, base, step; } turn; // the loop this thread is in, and what it has taken of the pile

static void tried_loop(uint64_t trip);
static int take_turn(uint64_t *first, uint64_t *last) { // the next chunk for this thread, or 0
	if (turn.at == turn.to) {
		if (trying) { tried_loop(turn.trip); return 0; }
		Pile *p = &pile[turn.loop];
		uint64_t threads = REAL(omp_get_num_threads)();
		pthread_mutex_lock(&pile_lock);
		if (p->at == p->to && !p->over && turn.trip) {
			Hello hello = {.number = number, .pid = getpid(), .secret = secret, .what = WANTS};
			Want w = {turn.loop, p->asked++, turn.trip, turn.chunk > turn.trip / threads ? turn.chunk : turn.chunk * threads, turn.chunk < turn.trip ? turn.chunk : turn.trip};
			Deal d;
			double asked = now();
			for (int s, ok = 0; !ok;) {
				if ((s = dial(&original, 2000)) >= 0) { ok = all(s, &hello, sizeof hello, 1) && all(s, &w, sizeof w, 1) && all(s, &d, sizeof d, 0); hang_up(s); }
				else if (local && sys(SYS_getppid, 0, 0, 0, 0, 0, 0) == 1) sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
				if (!ok) usleep(3000);
			}
			p->at = d.first; p->to = d.first + d.count; p->over = !d.count;
			waited += now() - asked;
		}
		uint64_t left = p->to - p->at, chunks = left / turn.chunk / (16 * threads); // several at a time, while there are many
		uint64_t n = chunks > 1 ? chunks * turn.chunk : turn.chunk;
		if (n > left) n = left;
		turn.at = p->at; turn.to = p->at += n;
		pthread_mutex_unlock(&pile_lock);
		if (!n) return 0;
	}
	uint64_t n = turn.to - turn.at;
	if (!turn.guided && n > turn.chunk) n = turn.chunk;
	*first = turn.at; *last = (turn.at += n) - 1;
	return 1;
}

static void deal_pieces(uint64_t of) { turn.guided = 0; turn.loop = loops_met++; turn.trip = of; turn.chunk = 1; turn.at = turn.to = 0; }

/* In the original: the merge. */

static size_t size_of(const Hello *h) { return h->bytes + h->chunks * sizeof(Chunk) + h->said; } // what it said comes last

static void *hear(void *of) { // one copy's answer, each on a thread of its own
	Copy *c = of;
	int state = BROKE_OFF;
	if (!all(c->socket, c->values, sizeof c->values, 0)) goto end;
	c->data = (char *)syscall(SYS_mmap, NULL, size_of(&c->hello) + PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
	if (c->data == MAP_FAILED || !all(c->socket, c->data, size_of(&c->hello), 0) || !all(c->socket, "k", 1, 1)) goto end;
	c->merged = now();
	state = HERE;
end:
	__atomic_store_n(&c->state, state, __ATOMIC_RELEASE);
	return NULL;
}
static void drop(Copy *c) {
	if (c->thread) pthread_join(c->thread, NULL);
	if (c->socket >= 0) hang_up(c->socket);
	if (c->pulse >= 0) hang_up(c->pulse);
	if (c->data && c->data != MAP_FAILED) syscall(SYS_munmap, c->data, size_of(&c->hello) + PAGE);
}

// What a copy sent of one page. A page that one copy sent is taken as it is: what that copy did not write there is what the
// original has. A page from several is looked at 4 bytes at a time, and each number taken from the one copy that changed it.
enum { HALVES = PAGE / 4, BUCKETS = 1 << 14 };
typedef struct Piece { uint32_t *page; char *from; uint16_t first, halves; uint8_t copy, shared; struct Piece *next; } Piece;
static Piece *bucket[BUCKETS];

static const char *settle(Piece *first, int write) { // one page that several copies sent: whether they agree, and then what they make of it
	static char said[80];
	uint8_t owner[HALVES] = {0}; uint32_t value[HALVES];
	for (Piece *p = first; p; p = p->next) if (p->page == first->page) for (int w = 0; w < p->halves; w++) {
		int half = p->first + w; uint32_t new; memcpy(&new, p->from + 4 * w, 4);
		if (new == first->page[half]) continue;
		int other = owner[half] ? owner[half] : word == 8 ? owner[half ^ 1] : 0;
		if (other && other != p->copy + 1) { snprintf(said, sizeof said, "copies %d and %d both changed the word at %p", other - 1, p->copy, (void *)(first->page + half)); return said; }
		owner[half] = p->copy + 1; value[half] = new;
	}
	if (write) for (int w = 0; w < HALVES; w++) if (owner[w]) first->page[w] = value[w];
	return NULL;
}

typedef struct { Piece *from, *to; pthread_t thread; } Batch;
static void *lay(void *of) { // the first write to each page after a point costs the machine a fault, so several processors share them
	Batch *b = of;
	for (Piece *p = b->from; p < b->to; p++) if (p->shared == 2) settle(p, 1); else if (!p->shared) memcpy(p->page + p->first, p->from, 4 * p->halves);
	return NULL;
}

static int room_for(size_t bytes) { // what the copies send is held beside the program's own memory until it is merged
	char line[128]; size_t kib = SIZE_MAX / 1024;
	FILE *f = fopen("/proc/meminfo", "re");
	while (f && fgets(line, sizeof line, f)) if (sscanf(line, "MemAvailable: %zu", &kib) == 1) break;
	if (f) fclose(f);
	return bytes / 1024 + (64 << 10) < kib;
}

static const char *merge(Copy *all_of, size_t *pages, size_t *sent) {
	const char *why = NULL;
	size_t most = 0, n = 0;
	for (int i = 0; i < copies; i++) *sent += all_of[i].hello.bytes, most += all_of[i].hello.bytes / PAGE + 2 * all_of[i].hello.chunks + 2;
	Piece *piece = __libc_malloc(most * sizeof *piece);
	if (!piece) return "no memory to merge in";
	for (int i = 0; i < copies; i++) {
		char *p = all_of[i].data;
		for (uint64_t k = 0; k < all_of[i].hello.chunks - (all_of[i].hello.reductions > 0); k++) {
			Chunk c; memcpy(&c, p, sizeof c); p += sizeof c;
			for (char *at = c.at, *end = c.at + c.size, *next; at < end; at = next) {
				uint32_t *base = (uint32_t *)((uintptr_t)at & ~(uintptr_t)(PAGE - 1));
				next = (char *)base + PAGE < end ? (char *)base + PAGE : end;
				Piece **slot = &bucket[((uintptr_t)base / PAGE * 0x9e3779b97f4a7c15) >> 50];
				Piece *new = &piece[n++];
				*new = (Piece){base, p + (at - c.at), (uint32_t *)at - base, (next - at) / 4, i, 0, *slot};
				for (Piece *q = *slot; q; q = q->next) if (q->page == base) new->shared = q->shared = 1;
				*slot = new;
			}
			p += c.size;
		}
	}
	for (size_t i = n; i-- > 0 && !why;) if (piece[i].shared) { // the last sent comes first in its bucket, and has all others of its page after it
		int seen = 0;
		for (Piece *q = bucket[((uintptr_t)piece[i].page / PAGE * 0x9e3779b97f4a7c15) >> 50]; q != &piece[i]; q = q->next) seen |= q->page == piece[i].page;
		if (!seen) { piece[i].shared = 2; why = settle(&piece[i], 0); }
	}
	if (!why) {
		Batch batch[8];
		long hands = sysconf(_SC_NPROCESSORS_ONLN);
		if (hands > 8) hands = 8;
		if (hands > (long)(n / 128) + 1) hands = n / 128 + 1;
		for (long h = 0; h < hands; h++) {
			batch[h] = (Batch){piece + n * h / hands, piece + n * (h + 1) / hands, 0};
			if (h && pthread_create(&batch[h].thread, NULL, lay, &batch[h])) batch[h].thread = 0, lay(&batch[h]);
		}
		lay(&batch[0]);
		for (long h = 1; h < hands; h++) if (batch[h].thread) pthread_join(batch[h].thread, NULL);
		for (int i = 0; i < copies; i++) if (all_of[i].hello.used > used[i + 1]) used[i + 1] = all_of[i].hello.used;
	}
	*pages = n;
	memset(bucket, 0, sizeof bucket);
	__libc_free(piece);
	return why;
}

/* The regions. */

extern int32_t __kmpc_global_thread_num(void *);
typedef void Fork(void *, int32_t, Micro *, ...);

enum { VARIABLES = 256 };
#define FEW(i) a[i], a[(i) + 1], a[(i) + 2], a[(i) + 3], a[(i) + 4], a[(i) + 5], a[(i) + 6], a[(i) + 7]
#define SOME(i) FEW(i), FEW((i) + 8), FEW((i) + 16), FEW((i) + 24), FEW((i) + 32), FEW((i) + 40), FEW((i) + 48), FEW((i) + 56)
static void call(Fork *to, void *loc, int n, Micro *f, void **a) {
	to(loc, n, f, SOME(0), SOME(64), SOME(128), SOME(192));
}
static void nothing(int32_t *g, int32_t *b, ...) {}

// A static loop gives each thread one stretch of iterations, and a program may count on that: what it keeps for itself goes
// from one to the next. But some stretches take longer, and then all wait for one thread. So if such a loop is all there is in
// the region, it is cut into many stretches, and the whole region is run anew for each, as one more thread would run it.
enum { PIECES = 16 }; // for each thread of each copy
static int static_loops, other_loops, folds;
static __thread uint64_t piece, piece_of;
static int take_turn(uint64_t *first, uint64_t *last);
static void deal_pieces(uint64_t of);
static uint64_t rehearsed_path; static __thread uint64_t path; // which loops a thread came to, in turn
static void met(void *caller) { path = (path ^ (uintptr_t)caller) * 0x9e3779b97f4a7c15 + 1; }
static struct { Micro *f; void **a; } whole;
static void followed(int32_t *g, int32_t *b, ...) { // the region on one thread of a copy: it must come to the loops the rehearsal came to, or some copy left out a share that no other does
	void **a = whole.a;
	int pieces = !rehearsing && static_loops == 1 && !other_loops && !folds;
	uint64_t of = (uint64_t)PIECES * copies * REAL(omp_get_num_threads)(), last;
	if (pieces) deal_pieces(of);
	do {
		if (pieces) { if (!take_turn(&piece, &last)) break; piece_of = of; }
		path = 0;
	((void (*)(int32_t *, int32_t *, ...))whole.f)(g, b, SOME(0), SOME(64), SOME(128), SOME(192));
		if (!rehearsing && path != rehearsed_path) tell("a region whose loops depend on what its loops find");
	} while (pieces);
	piece_of = 0;
	if (rehearsing) rehearsed_path = path;
}

void __kmpc_push_num_threads(void *l, int32_t g, int32_t n) { if (copies && PROGRAMS()) pushed = n; REAL(__kmpc_push_num_threads)(l, g, n); }
void __kmpc_push_proc_bind(void *l, int32_t g, int32_t kind) { if (copies && PROGRAMS()) bound = 1; REAL(__kmpc_push_proc_bind)(l, g, kind); }
static void on_one_thread(void *loc) { REAL(__kmpc_push_num_threads)(loc, REAL(__kmpc_global_thread_num)(loc), 1); }

static struct { Fork *real; void *loc; int n; Micro *f; void **a; ucontext_t back, there; } job;
static void on_the_side(void) { on_one_thread(job.loc); call(job.real, job.loc, job.n, job.f, job.a); }
static int fold_them(Fork *real, void *loc, int n, Micro *f, void **a) { // the region once more, for its reduction alone, on a stack of its own: the main one is then free for the copies' values at the addresses they had
	struct rlimit most; getrlimit(RLIMIT_STACK, &most);
	size_t size = (most.rlim_cur < PART ? most.rlim_cur : PART) + (1 << 20);
	char *stack = (char *)syscall(SYS_mmap, NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
	if (stack == MAP_FAILED) return 0;
	job.real = real; job.loc = loc; job.n = n; job.f = f; job.a = a;
	getcontext(&job.there);
	job.there.uc_stack.ss_sp = stack; job.there.uc_stack.ss_size = size; job.there.uc_link = &job.back;
	makecontext(&job.there, on_the_side, 0);
	phantom = 1;
	swapcontext(&job.back, &job.there);
	phantom = 0;
	syscall(SYS_munmap, stack, size);
	return 1;
}

static void rehearse(Fork *real, void *loc, int n, Micro *f, void **a) { // on one thread, with no iterations: it must not write
	size_t frames = stack_top - frame;
	char *kept = __libc_malloc(frames);
	memcpy(kept, frame, frames);
	rehearsing = 1;
	on_one_thread(loc);
	whole.f = f; whole.a = a;
	call(real, loc, 0, followed, a);
	rehearsing = 0;
	if (!looped) tell("a region with no loop to share out");
	if (sys(SYS_lseek, said_err, 0, SEEK_END, 0, 0, 0) > 0) tell("standard error written outside the loops");
	for (int i = 0; i < tracking; i++) if (memchr(written[i], 1, (tracked[i].to - tracked[i].from) / PAGE)) tell("a region that writes outside its loops");
	// What a thread allocates for itself is no write yet: nobody else can come to it, unless its address is written somewhere that is watched.
	if (memcmp(kept, frame, frames)) tell("a region that writes outside its loops");
}

static int copy_here(int i) { snprintf(who, sizeof who, "mch_local%d@here", i); return i; }

static int split(double limit) { // this copy's number, or in the original -1; -2 if no copies can be had, and -3 if they could not answer
	struct sockaddr_in any = {.sin_family = AF_INET, .sin_port = htons(port)};
	static int owner;
	int one = 1;
	if (owner != getpid()) door = -1, owner = getpid(); // a child the program made must not answer at its parent's door
	struct sockaddr_in still; socklen_t length = sizeof still;
	if (door >= 0 && (getsockname(door, (void *)&still, &length) || still.sin_port != original.sin_port)) door = -1; // the program has closed it
	if (door < 0) {
		socklen_t size = sizeof any;
		if (local) { original.sin_family = AF_INET; original.sin_addr.s_addr = htonl(INADDR_LOOPBACK); } else original = own_address();
		if (!original.sin_family) return -3;
		door = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
		setsockopt(door, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
		if (local) any.sin_port = 0;
		if (bind(door, (void *)&any, sizeof any) || listen(door, 64)) { close(door); door = -1; return -3; }
		getsockname(door, (void *)&any, &size);
		original.sin_port = any.sin_port;
	}
	if (!local) return machine_fork(round_number, copies, limit);
	for (int i = 0; i < copies; i++) if (!fork()) return copy_here(i);
	return -1;
}

static const char *not_now(int n) { // why this region is not one to share out
	static int said;
	unsigned long long now_loaded = 0;
	if (off) { if (!said++) note("off: %s\n", off); return off; }
	if (n > VARIABLES) return "more shared variables than it passes on";
	if (pushed == 1) return "a region for one thread"; // which may count on what the iteration before left it
	if (syscall(SYS_gettid) != getpid()) return "a region of another thread";
	struct rlimit most;
	if ((char *)&most > stack_top || (!getrlimit(RLIMIT_STACK, &most) && (size_t)(stack_top - (char *)&most) > most.rlim_cur)) return "a region on a stack of the program's own";
	if (REAL(omp_get_num_teams)() > 1) return "a region of one of several teams";
	dl_iterate_phdr(count_loaded, &now_loaded);
	if (now_loaded != loaded) return off = "a library loaded since it started";
	return NULL;
}

// A signal the program handles would change its memory while copies start from it, or in a copy. It is kept until the region is over.
static struct sigaction kept_for[SIGNALS + 1]; static volatile sig_atomic_t came[SIGNALS + 1];
static void later(int sig) { came[sig] = 1; }
static void hold(int on) {
	struct sigaction wait = {.sa_handler = later, .sa_flags = SA_RESTART};
	for (int sig = 1; sig <= SIGNALS; sig++) {
		if (sig == SIGSEGV || sig == SIGBUS || sig == SIGFPE || sig == SIGILL || sig == SIGTRAP || sig == SIGABRT || sig == SIGSYS || sig == SIGKILL || sig == SIGSTOP) continue;
		struct sigaction *was = &kept_for[sig];
		if (on) { if (!sigaction(sig, NULL, was) && was->sa_handler != SIG_DFL && was->sa_handler != SIG_IGN) sigaction(sig, &wait, NULL); else was->sa_handler = SIG_DFL; }
		else if (was->sa_handler != SIG_DFL) { sigaction(sig, was, NULL); if (came[sig]) came[sig] = 0, raise(sig); }
	}
}

// Whether a region is worth a fork is known once it has had one: its copies say how long they worked, and at home it would take
// as long as all of them together. One that took longer than that with its fork runs at home from then on, and is timed there:
// when it has grown long enough for a fork to pay, it gets one again.
typedef struct { Micro *f; double cost; int home, tried; } Habit; // cost: ms that a fork of it took beyond the work
static double learned; // what a fork cost last
static double usual(void) { // before the first: more, the more memory the program has to bring along. Measured: 1.2 s for little, 4 to 6 s for 250 MB
	long all = 0, held = 0;
	if (learned) return learned;
	if (local) return 5;
	FILE *f = fopen("/proc/self/statm", "re");
	if (!f || fscanf(f, "%ld %ld", &all, &held) != 2) held = 0;
	if (f) fclose(f);
	return 1200 + held * 4096.0 / 1e6 * 12;
}
static Habit habit[256];
static Habit *habit_of(Micro *f) {
	for (size_t i = 0; i < sizeof habit / sizeof *habit; i++) if (habit[i].f == f || !habit[i].f) return habit[i].f = f, &habit[i];
	return NULL; // shortcut: with more regions than that, the rest fork each time
}

// How long would the region take here? A child of the process tries some of its iterations, on one thread and here and there
// in the loop, and is thrown away with all it wrote. So a short region, or one that would be refused, does not cost a fork.
static double loop_began, loop_trip, loop_ran, estimate; static uint64_t trial_at, trial_n = 1;
static double trial(void *loc, Micro *f, void **a) { // ms, or -REFUSED, or -UNKNOWN
	int way[2], end = 0; double ms = -UNKNOWN; int32_t g = REAL(__kmpc_global_thread_num)(loc), b = 0;
	if (pipe2(way, O_CLOEXEC)) return ms;
	pid_t child = syscall(SYS_clone, 0, 0, 0, 0, 0); // not fork(): libomp would begin anew in it
	if (!child) {
		double from = now(), sum = 0; int n = 0;
		number = 0; trying = 1; frame = NULL;
		listen_in();
		if (!shut_in()) sys(SYS_exit_group, UNKNOWN, 0, 0, 0, 0, 0);
		for (int k = 0; k < 64 && now() - from < 60; k++) {
			trial_at = (k * 37 + 11) % 64;
			for (int twice = 0; twice < 2; twice++) { // the first time brings in the memory, which here costs more than the work
				estimate = loop_ran = 0;
				((void (*)(int32_t *, int32_t *, ...))f)(&g, &b, SOME(0), SOME(64), SOME(128), SOME(192));
			}
			if (loop_ran < 1 && trial_n < 1 << 20) trial_n *= 8, sum = n = 0; // too short to time well
			sum += estimate; n++;
		}
		sum /= n;
		sys(SYS_write, way[1], (long)&sum, sizeof sum, 0, 0, 0);
		sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
	}
	close(way[1]);
	if (child > 0) {
		struct pollfd wait = {way[0], POLLIN, 0};
		if (poll(&wait, 1, 1000) == 0) ms = 1e9; // it takes longer than that for a few iterations
		else if (read(way[0], &ms, sizeof ms) == sizeof ms) ms /= pushed ? pushed : REAL(omp_get_max_threads)();
		else ms = -UNKNOWN;
		kill(child, SIGKILL);
		waitpid(child, &end, __WALL);
		if (ms == -UNKNOWN && WIFEXITED(end) && WEXITSTATUS(end) == REFUSED) ms = -REFUSED;
	}
	close(way[0]);
	return ms;
}

__attribute__((noinline)) void __kmpc_fork_call(void *loc, int32_t n, Micro *f, ...) {
	Fork *real = (Fork *)REAL(__kmpc_fork_call);
	if (n > VARIABLES) { fprintf(stderr, "tributary: a region with %d shared variables\n", n); abort(); } // shortcut: more than libomp's own Fortran limit, and never met
	void *a[VARIABLES] = {0};
	va_list given; va_start(given, f);
	for (int i = 0; i < n; i++) a[i] = va_arg(given, void *);
	va_end(given);
	if (number >= 0) tell("a region inside a region");
	if (!copies || in_region || not_now(n)) {
		call(real, loc, n, f, a);
		return;
	}

	double called = now();
	static int always = -1;
	if (always < 0) always = getenv("TRIBUTARY_ALWAYS") != NULL;
	Habit *known = always || copies < 2 ? NULL : habit_of(f);
	if (known && !known->tried++) {
		double ms = trial(loc, f, a), cost = usual();
		if (ms == -REFUSED || (ms >= 0 && ms * (copies - 1) / copies < cost)) {
			known->home = ms < 0 ? 2 : 1; known->cost = cost;
			if (ms < 0) note("a region of this program cannot be shared out, and stays here\n"); else note("a region of this program takes about %.0f ms, and a fork about %.0f ms: it stays here\n", ms, cost);
		}
	}
	if (known && known->home) {
		in_region = 1;
		call(real, loc, n, f, a);
		in_region = pushed = bound = 0;
		if (known->home == 1 && now() - called > 1.2 * known->cost * copies / (copies - 1)) known->home = 0;
		return;
	}
	frame = __builtin_dwarf_cfa();
	fflush(NULL); // or each copy would hold what was not out yet, and flush it as its own
	REAL(omp_get_max_threads)(); // libomp reads what it needs of the system now, not in a copy
	in_region = 1;
	FILE *random = fopen("/dev/urandom", "rb");
	if (!random || fread(&secret, sizeof secret, 1, random) != 1) abort();
	fclose(random);
	round_number = secret >> 34; // not a count: a second program on this machine would begin at 0 again, and be told that fork was made
	double limit = 1e3 * (getenv("TRIBUTARY_LIMIT") ? atoi(getenv("TRIBUTARY_LIMIT")) : 900), lost = getenv("TRIBUTARY_LOST") ? atoi(getenv("TRIBUTARY_LOST")) : 3000;
	hold(1);
	number = split(limit);
as_a_copy:
	if (number >= 0) {
		if (!local) kill(-1, SIGSTOP); // what else ran on the machine was copied too, and must not do its work twice
		hang_up(door);
		pthread_t pulse;
		pthread_create(&pulse, NULL, live, NULL);
		part = number + 1;
		looped = 0;
		listen_in();
		call(real, loc, 0, nothing, a); // libomp starts its threads, and itself in a copy of a process, before it is shut in too
		track();
		static char open[64];
		errno = 0;
		if (!shut_in()) { snprintf(open, sizeof open, "no way to shut it in (error %d)", errno); tell(open); }
		rehearse(real, loc, n, f, a);
		if (pushed) REAL(__kmpc_push_num_threads)(loc, REAL(__kmpc_global_thread_num)(loc), pushed);
		began = now();
		call(real, loc, 0, followed, a);
		tell(NULL);
	}
	const char *why = number == -2 ? "no copies could be had" : number == -3 ? "no way to listen for the copies" : NULL;
	double split_at = now() - called;
	Copy *c = __libc_calloc(copies, sizeof *c);
	for (int i = 0; i < copies; i++) c[i].pulse = c[i].socket = -1, c[i].started = now();
	double checked = now();
	givens = 0; memset(dealt, 0, sizeof dealt);
	for (int here = 0, again = 0; !why && here < copies;) {
		struct pollfd wait[MOST + 1] = {{.fd = door, .events = POLLIN}};
		for (int i = 0; i < copies; i++) wait[i + 1] = (struct pollfd){.fd = c[i].pulse, .events = POLLIN};
		poll(wait, copies + 1, 200);
		if (now() - called > limit) { why = "the copies did not answer in time"; break; }
		for (int i = 0; i < copies; i++) if (c[i].pulse >= 0 && wait[i + 1].revents) {
			char some[64];
			if (recv(c[i].pulse, some, sizeof some, MSG_DONTWAIT) > 0) c[i].last = now();
			else { hang_up(c[i].pulse); c[i].pulse = -1; c[i].last = now() - lost + 500; } // closed: it has half a second to be back
		}
		if (wait[0].revents) {
			int s = accept4(door, NULL, NULL, SOCK_CLOEXEC);
			struct timeval most = {0, 500000}; // one that calls and says nothing must not keep the others waiting: a copy calls again
			setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &most, sizeof most);
			Hello hello;
			Copy *of = NULL;
			if (all(s, &hello, sizeof hello, 0) && hello.secret == secret && hello.number < (uint32_t)copies) of = &c[hello.number];
			if (of && hello.what == WANTS) { deal(s, hello.number); hang_up(s); }
			else if (of && hello.what == LIVES) { if (of->pulse >= 0) hang_up(of->pulse); of->pulse = s; of->last = now(); }
			else if (!of || of->state != WAITED_FOR) { all(s, "k", 1, 1); hang_up(s); } // from a region that is over, or late with what another has answered: let it end
			else {
				of->hello = hello; of->socket = s; of->back = now();
				if (hello.refused) { why = of->hello.why; all(s, "k", 1, 1); break; }
				if (!room_for(size_of(&hello))) { why = "too little memory for what the copies wrote"; break; }
				most = (struct timeval){5, 0};
				setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &most, sizeof most);
				of->state = SENDING;
				pthread_create(&of->thread, NULL, hear, of);
			}
		}
		here = 0;
		int silent = 0;
		for (int i = 0; i < copies; i++) silent += c[i].state == WAITED_FOR && !c[i].last && !c[i].tries;
		if (silent && !local && now() - checked > 1000) { // it went on as soon as its point was taken: the copies may yet turn out not to come
			char text[64], body[160];
			checked = now();
			snprintf(text, sizeof text, "/role?round=%d", round_number);
			if (ask(text, body, sizeof body) >= 0 && !strcmp(body, "failed")) { why = "no copies could be had"; break; }
		}
		for (int i = 0; i < copies; i++) {
			int state = __atomic_load_n(&c[i].state, __ATOMIC_ACQUIRE);
			if (state == HERE) { here++; continue; }
			if (state == SENDING) continue;
			double quiet = now() - (c[i].last ? c[i].last : c[i].started);
			if (state == WAITED_FOR && quiet < (c[i].last ? lost : lost + 20000)) continue; // a machine takes a while to start
			if (++again > 2 * copies + 2) { why = "copies keep breaking off"; break; }
			note("copy %d is lost, %.0f ms after the call; started again\n", i, now() - called);
			drop(&c[i]);
			c[i] = (Copy){.pulse = -1, .socket = -1, .started = now(), .tries = c[i].tries + 1};
			if (local) { fflush(NULL); if (!fork()) { number = copy_here(i); goto as_a_copy; } }
			else {
				char text[96], body[64];
				snprintf(text, sizeof text, "/again?round=%d&number=%d&try=%d", round_number, i, c[i].tries);
				until(text, body, sizeof body, 10000);
			}
		}
	}
	for (int i = 0; i < copies; i++) if (c[i].thread) { pthread_join(c[i].thread, NULL); c[i].thread = 0; }
	double heard_at = now() - called;
	size_t pages = 0, sent = 0;
	for (int i = 0; i < copies && !why; i++) if (c[i].hello.reductions != c[0].hello.reductions) why = "copies that reduced different things";
	double merging = now();
	if (!why) why = merge(c, &pages, &sent);
	merging = now() - merging;
	if (!why) {
		heard = c;
		if (c[0].hello.reductions) { if (!fold_them(real, loc, n, f, a)) { fprintf(stderr, "tributary: no memory for a reduction\n"); abort(); } }
		else if (pushed || bound) call(real, loc, 0, nothing, a); // libomp keeps a clause for the next region it sees
		heard = NULL;
	}
	double done = now() - called;
	if (!why) for (int i = 0; i < copies; i++) for (size_t at = 0; at < c[i].hello.said;) {
		ssize_t wrote = write(2, c[i].data + size_of(&c[i].hello) - c[i].hello.said + at, c[i].hello.said - at);
		if (wrote <= 0) break;
		at += wrote;
	}
	note("region %d: %s%s; split %.0f ms, heard all %.0f ms, merged in %.0f ms, done %.0f ms; %zu bytes sent, %zu pages\n", regions, why ? "ran here: " : "merged", why ? why : "", split_at, heard_at, merging, done, sent, pages);
	double work = 0;
	for (int i = 0; i < copies; i++) work += c[i].hello.worked;
	if (!why && copies > 1) learned = done - work / copies;
	if (known && !why && done > work) {
		known->home = 1; known->cost = done - work / copies;
		note("region %d: from now on it runs here, where it takes about %.0f ms, and a fork costs %.0f ms\n", regions, work, known->cost);
	}
	if (!local && number != -3) {
		char text[3900], body[64];
		int at = snprintf(text, sizeof text, "/done?round=%d&secret=%016llx&pid=%d&returned=%.0f&back=%.0f&merged=%.0f&wrong=0&copies=", round_number, (unsigned long long)secret, getpid(), split_at, heard_at, done);
		for (int i = 0; i < copies; i++) if (c[i].state == HERE) at += snprintf(text + at, sizeof text - at, "%d_%s_%016llx_%d_%.0f_%.0f,", i, c[i].hello.who, (unsigned long long)c[i].hello.secret, c[i].hello.pid, c[i].back - called, c[i].merged - called);
		until(text, body, sizeof body, 10000); // a service that is gone holds nothing up
	}
	for (int i = 0; i < copies; i++) drop(&c[i]);
	if (local) while (waitpid(-1, NULL, WNOHANG) > 0);
	__libc_free(c);
	regions++;
	number = -1;
	hold(0);
	if (why) call(real, loc, n, f, a); // nothing here has changed, so it can simply run
	in_region = pushed = bound = 0;
}

/* Inside a region: each copy gets its share of a loop's iterations, and libomp shares that out among its threads. */

static int empty(void) { return phantom || rehearsing; }
static int sharing(void) { return number >= 0 || phantom; }

static uint64_t cut(uint64_t trip, uint64_t n, uint64_t of) { // where share n of so many begins: at a multiple of 8 if there are many, so that small numbers side by side in 8 bytes stay with one copy
	uint64_t at = (__uint128_t)trip * n / of;
	return n < of && trip >= 512ul * copies ? at & ~7ul : at;
}
static uint64_t try_loop(uint64_t trip, uint64_t *n) { // where in the loop a trial runs, and how many iterations
	*n = trial_n < trip ? trial_n : trip;
	loop_trip = trip; loop_began = now();
	return (trip - *n) * trial_at / 63;
}
static void tried_loop(uint64_t trip) { double took = now() - loop_began; loop_ran += took; if (trip) estimate += took / (trial_n < trip ? trial_n : trip) * trip; }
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
int omp_get_num_threads(void) { return (empty() || trying) && PROGRAMS() ? team() : REAL(omp_get_num_threads)(); }
int omp_get_team_size(int level) { return (empty() || trying) && PROGRAMS() && level == 1 ? team() : REAL(omp_get_team_size)(level); }
int omp_in_parallel(void) { return (empty() || trying) && PROGRAMS() ? team() > 1 : REAL(omp_in_parallel)(); }
int omp_get_active_level(void) { return (empty() || trying) && PROGRAMS() ? team() > 1 : REAL(omp_get_active_level)(); }
int omp_get_thread_num(void) { if (number >= 0 && PROGRAMS()) tell("a region that asks which thread it is on"); return REAL(omp_get_thread_num)(); }

enum { MARKS = 3 << 29, CHUNKED = 33, STATIC = 34, DYNAMIC = 35, GUIDED = 36, ORDERED = 64 }; // libomp's kinds of schedule; the marks are for monotonic or not
static __thread int not_last;
#define LOOPS(N, T, S) \
	void __kmpc_dispatch_init_##N(void *l, int32_t g, int32_t kind, T from, T to, S step, S chunk) { \
		if (number >= 0 && (kind & ~MARKS) >= ORDERED) tell("an ordered loop"); \
		int plain = kind & ~MARKS; \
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
__attribute__((noinline)) static int32_t reduce(int32_t got, int32_t n, void *data, Fold *fold) {
	void **ours = data;
	if (phantom) {
		for (int i = 0; i < copies; i++) {
			char *p = heard[i].data; Chunk k;
			for (uint64_t at = 0;; p += sizeof k + k.size) { memcpy(&k, p, sizeof k); if (++at == heard[i].hello.chunks) break; }
			char *kept = __libc_malloc(k.size);
			memcpy(kept, k.at, k.size); memcpy(k.at, p + sizeof k, k.size);
			fold(ours, heard[i].values);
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
	for (int i = 0; i < n; i++) if ((char *)ours[i] < at || (char *)ours[i] >= frame) tell("a reduction off the main thread's stack, or of an array of its own length");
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
IN_NO_COPY(void, __kmpc_serialized_parallel, (void *l, int32_t g), (l, g), "a region inside a region")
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

#pragma clang attribute pop
