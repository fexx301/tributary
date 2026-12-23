// Runs the parallel loops of a program built with Clang's OpenMP on copies of its machine, and merges what they wrote.
// LD_PRELOAD it beside the program's own libomp, which still runs each copy's share on all of that copy's processors.
//
//   TRIBUTARY=2                     copies to make of the machine
//   TRIBUTARY_SERVICE=10.64.255.200 the host service. "fork" makes copies of the process instead, to test the merge
//   TRIBUTARY_WORD=4                two copies may change the two halves of 8 bytes: only for a program that changes no
//                                   8-byte number from several threads. Without it, 4-byte numbers side by side can collide
//   TRIBUTARY_LOST=3000             ms without a sign of life after which a copy is started again, from the same point
//   TRIBUTARY_STATS=1               a line for each region on standard error
//
// The original waits while the copies run, so its memory is what they all started from. Each copy sends the pages it wrote.
// The original finds the 8-byte words each one changed. If no word was changed by two, all of it is applied; else nothing
// is, and the region runs here as if this library were not there. Whatever the library cannot vouch for goes the same way.
//
// Not seen, and so not merged: what a region writes into memory that libc allocated inside a function of its own other than
// malloc's family and strdup (getline's buffer, for one), and into libc's own state (rand). Shared writable mappings turn
// the library off.
//
// A copy says every 300 ms that it lives. One that stops, with its machine, its server or the network, is started again
// elsewhere: the original has not changed, so the new one does the very same. The first whole answer for a number counts.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <link.h>
#include <pthread.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include "machine.h"

enum { MOST = 16, PORT = 7001, PAGE = 4096, REDUCTIONS = 64, IMAGES = 64, MAPS = 256 };
#define ARENA ((char *)0x200000000000) // the program's own allocations: part 0 is the original's, part n+1 copy n's
#define PART (64ul << 30)

typedef void Micro(int32_t *, int32_t *, ...);
typedef struct { uint32_t number, pid, refused, reductions, alive; uint64_t secret, chunks, bytes, used, said; char who[104], why[64]; } Hello;
typedef struct { char *at; size_t size; } Chunk; // then its bytes
enum { WAITED_FOR, SENDING, HERE, BROKE_OFF };
typedef struct {
	Hello hello; char *data; char *values[REDUCTIONS]; double back, merged; int socket; pthread_t thread;
	int state;             // the thread that hears its answer sets the last two
	int pulse, tries;      // the connection it says it lives on, or -1; how often it was started
	double started, last;  // when it was asked for, and the last sign of life
} Copy;

static int copies, local, stats, port = PORT, word = 8;
static int number = -1, in_region, phantom; // number: in a copy, its own
static volatile int looped;
static char *frame, *stack_top;         // the program's frames on the main thread's stack
static struct { char *from, *to; } image[IMAGES], runtime[8], map[MAPS]; // written data of the program and its libraries; the code of what runs it; what it mapped
static int images, runtimes, maps, too_many;
static size_t used[MOST + 1];
static int part;
static pthread_mutex_t arena_lock = PTHREAD_MUTEX_INITIALIZER;
static struct sockaddr_in original;
static int door = -1, regions, round_number; // round_number: names a fork to the host service, new for each region of each program
static Copy *heard;                     // in the original, while it folds a reduction

#define REAL(name) ({ static __typeof__(&name) real; if (!real) real = (__typeof__(&name))dlsym(RTLD_NEXT, #name); real; })
#define note(...) do { if (stats) fprintf(stderr, "tributary: " __VA_ARGS__); } while (0)

/* The program's memory. Everything that code of the program, of libstdc++ and of any other library allocates is merged.
   What libc, libomp and this library keep for themselves is not: it differs between copies by right. */

extern void *__libc_malloc(size_t); extern void __libc_free(void *); extern void *__libc_calloc(size_t, size_t);
extern void *__libc_realloc(void *, size_t); extern void *__libc_memalign(size_t, size_t);

static int mine(void *p) { return (char *)p >= ARENA && (char *)p < ARENA + PART * (MOST + 1); }

static void *take(size_t size, size_t align) { // shortcut: never reuses what is freed; a program that frees a lot needs a real allocator
	pthread_mutex_lock(&arena_lock);
	char *at = (char *)(((uintptr_t)ARENA + part * PART + used[part] + 16 + align - 1) & ~(align - 1));
	used[part] = at + size - (ARENA + part * PART);
	pthread_mutex_unlock(&arena_lock);
	if (used[part] > PART) { errno = ENOMEM; return NULL; }
	((size_t *)at)[-1] = size;
	return at;
}
static int runs_it(char *caller) { for (int i = 0; i < runtimes; i++) if (caller >= runtime[i].from && caller < runtime[i].to) return 1; return 0; }
#define PROGRAMS() (copies && !runs_it(__builtin_return_address(0)))
void *malloc(size_t n) { return PROGRAMS() ? take(n, 16) : __libc_malloc(n); }
void *calloc(size_t a, size_t b) { size_t n; if (!PROGRAMS()) return __libc_calloc(a, b); if (__builtin_mul_overflow(a, b, &n)) { errno = ENOMEM; return NULL; } return take(n, 16); }
void free(void *p) { if (!mine(p)) __libc_free(p); }
void *realloc(void *p, size_t n) {
	if (p ? !mine(p) : !PROGRAMS()) return __libc_realloc(p, n);
	void *to = take(n, 16);
	if (p && to) { size_t had = ((size_t *)p)[-1]; memcpy(to, p, had < n ? had : n); }
	return to;
}
void *memalign(size_t a, size_t n) { return PROGRAMS() ? take(n, a < 16 ? 16 : a) : __libc_memalign(a, n); }
void *aligned_alloc(size_t a, size_t n) { return PROGRAMS() ? take(n, a < 16 ? 16 : a) : __libc_memalign(a, n); }
int posix_memalign(void **to, size_t a, size_t n) { *to = PROGRAMS() ? take(n, a < 16 ? 16 : a) : __libc_memalign(a, n); return *to ? 0 : ENOMEM; }

char *strdup(const char *from) { size_t n = strlen(from) + 1; char *to = PROGRAMS() ? take(n, 16) : __libc_malloc(n); return to ? memcpy(to, from, n) : NULL; }
char *strndup(const char *from, size_t most) { size_t n = strnlen(from, most); char *to = PROGRAMS() ? take(n + 1, 16) : __libc_malloc(n + 1); if (to) { memcpy(to, from, n); to[n] = 0; } return to; }

static void forget(char *from, char *to) { // shortcut: a part unmapped out of the middle of a mapping forgets the rest above it too
	for (int i = 0; i < maps; i++) if (map[i].from < to && map[i].to > from) { if (map[i].from < from) map[i].to = from; else map[i--] = map[--maps]; }
}
void *mmap(void *at, size_t size, int prot, int flags, int f, off_t offset) {
	void *got = (void *)syscall(SYS_mmap, at, size, prot, flags, f, offset);
	if (got != MAP_FAILED && PROGRAMS()) {
		pthread_mutex_lock(&arena_lock);
		char *to = (char *)got + ((size + PAGE - 1) & ~(size_t)(PAGE - 1));
		forget(got, to);
		if (prot & PROT_WRITE) { if (maps == MAPS || (flags & MAP_SHARED)) too_many = 1; else { map[maps].from = got; map[maps++].to = to; } }
		pthread_mutex_unlock(&arena_lock);
	}
	return got;
}
void *mmap64(void *, size_t, int, int, int, off_t) __attribute__((alias("mmap")));
int munmap(void *at, size_t size) {
	if (PROGRAMS()) { pthread_mutex_lock(&arena_lock); forget(at, (char *)at + ((size + PAGE - 1) & ~(size_t)(PAGE - 1))); pthread_mutex_unlock(&arena_lock); }
	return syscall(SYS_munmap, at, size);
}

static int look(struct dl_phdr_info *info, size_t size, void *unused) { // each object that is loaded, the program first
	static const char *const those[] = {"libc.so", "ld-linux", "libomp", "tributary.so", "libgcc_s", "libpthread", "libdl", "linux-vdso", "loader"};
	const char *name = strrchr(info->dlpi_name, '/');
	name = name ? name + 1 : info->dlpi_name;
	int is_runtime = 0;
	if (*info->dlpi_name) for (size_t i = 0; i < sizeof those / sizeof *those; i++) is_runtime |= !strncmp(name, those[i], strlen(those[i]));
	uintptr_t fixed = 0;
	for (int i = 0; i < info->dlpi_phnum; i++) if (info->dlpi_phdr[i].p_type == PT_GNU_RELRO) fixed = info->dlpi_addr + info->dlpi_phdr[i].p_vaddr + info->dlpi_phdr[i].p_memsz;
	for (int i = 0; i < info->dlpi_phnum; i++) {
		const ElfW(Phdr) *p = &info->dlpi_phdr[i];
		uintptr_t from = info->dlpi_addr + p->p_vaddr, to = from + p->p_memsz;
		if (p->p_type != PT_LOAD) continue;
		if (is_runtime) {
			if (!(p->p_flags & PF_X)) continue;
			if (runtimes == 8) too_many = 1; else { runtime[runtimes].from = (char *)from; runtime[runtimes++].to = (char *)to; }
			continue;
		}
		if (!(p->p_flags & PF_W)) continue;
		if (from < fixed && fixed <= to) from = fixed; // read-only once it is linked
		from &= ~(uintptr_t)(PAGE - 1); to = (to + PAGE - 1) & ~(uintptr_t)(PAGE - 1);
		if (from >= to) continue;
		if (images == IMAGES) too_many = 1; else { image[images].from = (char *)from; image[images++].to = (char *)to; }
	}
	return 0;
}

extern void *__libc_stack_end;

__attribute__((constructor)) static void start(void) {
	const char *n = getenv("TRIBUTARY"), *at = getenv("TRIBUTARY_SERVICE");
	int wanted = n ? atoi(n) : 0;
	if (wanted < 1 || wanted > MOST) return;
	stats = getenv("TRIBUTARY_STATS") != NULL;
	service = at ? at : "10.64.255.200";
	local = !strcmp(service, "fork");
	if (getenv("TRIBUTARY_WORD") && atoi(getenv("TRIBUTARY_WORD")) == 4) word = 4;
	stack_top = __libc_stack_end;
	dl_iterate_phdr(look, NULL);
	if (mmap(ARENA, PART * (MOST + 1), PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED_NOREPLACE, -1, 0) != ARENA) { fprintf(stderr, "tributary: off: no room for its arena\n"); return; }
	setenv("KMP_FORCE_REDUCTION", "tree", 1); // one thread of a copy then ends up with all of that copy's values
	copies = wanted; // from here on, what the program allocates is in the arena
}

/* In a copy: which pages were written. */

enum { TRACKED = IMAGES + MAPS + 1 };
static uint8_t *written[TRACKED]; // a byte for each page of each tracked range
static struct { char *from, *to; } tracked[TRACKED];
static int tracking;
static struct sigaction before;

static void fault(int sig, siginfo_t *info, void *context) {
	char *at = info->si_addr;
	for (int i = 0; i < tracking; i++) if (at >= tracked[i].from && at < tracked[i].to) {
		char *page = (char *)((uintptr_t)at & ~(uintptr_t)(PAGE - 1));
		written[i][(page - tracked[i].from) / PAGE] = 1;
		if (!mprotect(page, PAGE, PROT_READ | PROT_WRITE)) return;
	}
	sigaction(SIGSEGV, &before, NULL); // the program's own fault: let it have it
}

static void track(void) {
	struct sigaction now = {.sa_sigaction = fault, .sa_flags = SA_SIGINFO | SA_NODEFER};
	sigaction(SIGSEGV, &now, &before);
	for (int i = 0; i < images; i++) tracked[i].from = image[i].from, tracked[i].to = image[i].to;
	for (int i = 0; i < maps; i++) tracked[images + i].from = map[i].from, tracked[images + i].to = map[i].to;
	tracking = images + maps;
	if (used[0]) { tracked[tracking].from = ARENA; tracked[tracking++].to = ARENA + ((used[0] + PAGE - 1) & ~(size_t)(PAGE - 1)); }
	for (int i = 0; i < tracking; i++) {
		written[i] = __libc_calloc((tracked[i].to - tracked[i].from) / PAGE, 1);
		mprotect(tracked[i].from, tracked[i].to - tracked[i].from, PROT_READ);
	}
}

/* What a copy writes. Its standard error is passed on by the original. Anything else would be lost or done twice. */

static int said_out = -1, said_err = -1;
static uint64_t wrote_before;

static uint64_t wrote(void) { // bytes this process has written with write() and its like; what goes to sockets with send() is not in it
	char text[512] = "";
	int f = open("/proc/self/io", O_RDONLY | O_CLOEXEC);
	if (f < 0) return 0;
	ssize_t n = read(f, text, sizeof text - 1);
	close(f);
	char *at = n > 0 ? strstr(text, "wchar: ") : NULL;
	return at ? strtoull(at + 7, NULL, 10) : 0;
}

static void listen_in(void) {
	said_out = memfd_create("out", MFD_CLOEXEC); said_err = memfd_create("err", MFD_CLOEXEC);
	dup2(said_out, 1); dup2(said_err, 2);
	wrote_before = wrote();
}

static const char *wrote_what(void) { // why this copy's answer cannot count, if it cannot
	fflush(NULL);
	off_t out = lseek(said_out, 0, SEEK_END), err = lseek(said_err, 0, SEEK_END);
	if (out > 0) return "it writes to standard output inside a region";
	if (wrote() > wrote_before + (err > 0 ? err : 0)) return "it writes to a file inside a region";
	return NULL;
}

/* From a copy to the original. */

static uint64_t secret;

static void *live(void *unused) {
	Hello hello = {.number = number, .pid = getpid(), .secret = secret, .alive = 1};
	for (int s;; close(s), usleep(50000)) {
		while ((s = dial(&original, 2000)) < 0) { if (local && getppid() == 1) _exit(0); usleep(50000); }
		if (all(s, &hello, sizeof hello, 1)) while (all(s, "l", 1, 1)) usleep(300000);
	}
	return unused;
}

static char *reduction, *reduction_at, *values[REDUCTIONS]; static size_t reduction_size; static int reductions;

static int put(int s, void *at, size_t size) { Chunk c = {at, size}; return all(s, &c, sizeof c, 1) && all(s, at, size, 1); }

static _Noreturn void tell(const char *refused) { // sends what this copy did, or why it did not, and ends it
	static pthread_mutex_t once = PTHREAD_MUTEX_INITIALIZER;
	pthread_mutex_lock(&once);
	if (!refused) refused = wrote_what();
	Hello hello = {.number = number, .pid = getpid(), .refused = refused != NULL, .reductions = reductions, .secret = secret};
	snprintf(hello.who, sizeof hello.who, "%s", who);
	snprintf(hello.why, sizeof hello.why, "%s", refused ? refused : "");
	char *mine_from = ARENA + part * PART;
	size_t tail = (used[part] + 7) & ~7ul, frames = (stack_top - frame) & ~7ul;
#define EACH(run) for (int i = 0; i < tracking; i++) for (char *p = tracked[i].from; p < tracked[i].to;) { char *q = p; while (q < tracked[i].to && written[i][(q - tracked[i].from) / PAGE]) q += PAGE; if (q > p) run; p = q > p ? q : p + PAGE; }
	if (!refused) {
		hello.used = tail;
		EACH((hello.chunks++, hello.bytes += q - p))
		hello.chunks += 1 + (tail > 0) + (reduction != NULL);
		hello.bytes += frames + tail + reduction_size;
	}
	off_t said = lseek(said_err, 0, SEEK_END);
	char *text = NULL;
	if (!refused && said > 0 && (text = mmap(NULL, said, PROT_READ, MAP_SHARED, said_err, 0)) != MAP_FAILED) hello.said = said;
	for (int s;; close(s), usleep(20000)) {
		while ((s = dial(&original, 20000)) < 0) { if (local && getppid() == 1) _exit(0); usleep(3000); }
		char heard;
		int ok = all(s, &hello, sizeof hello, 1) && all(s, values, sizeof values, 1);
		if (!refused) {
			EACH(ok = ok && put(s, p, q - p))
			ok = ok && put(s, frame, frames) && (!tail || put(s, mine_from, tail));
			Chunk c = {reduction_at, reduction_size};
			if (reduction) ok = ok && all(s, &c, sizeof c, 1) && all(s, reduction, reduction_size, 1);
			if (hello.said) ok = ok && all(s, text, hello.said, 1);
		}
		if (ok && all(s, &heard, 1, 0)) break;
	}
	if (local) _exit(0);
	for (;;) pause();
}

/* In the original: the merge. */

static void *hear(void *of) { // one copy's connection, each on a thread of its own
	Copy *c = of;
	int state = BROKE_OFF;
	if (!all(c->socket, c->values, sizeof c->values, 0)) goto end;
	size_t size = c->hello.bytes + c->hello.chunks * sizeof(Chunk) + c->hello.said; // what it said comes last
	c->data = mmap(NULL, size + PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
	if (c->data == MAP_FAILED || !all(c->socket, c->data, size, 0) || !all(c->socket, "k", 1, 1)) goto end;
	c->merged = now();
	state = HERE;
end:
	__atomic_store_n(&c->state, state, __ATOMIC_RELEASE);
	return NULL;
}

typedef struct Page { uint32_t *at; uint8_t owner[PAGE / 4]; uint32_t half[PAGE / 4]; struct Page *next; } Page;
static Page *table[1 << 14];

static Page *page(uint32_t *at) {
	Page **slot = &table[((uintptr_t)at / PAGE * 0x9e3779b97f4a7c15) >> 50];
	for (Page *p = *slot; p; p = p->next) if (p->at == at) return p;
	Page *p = __libc_calloc(1, sizeof *p);
	p->at = at; p->next = *slot;
	return *slot = p;
}

static void *translate(Copy *c, char *at) { // where the original holds what was at `at` in the copy, as it was at its reduction
	void *found = NULL;
	char *p = c->data;
	for (uint64_t i = 0; i < c->hello.chunks; i++) {
		Chunk k; memcpy(&k, p, sizeof k); p += sizeof k;
		if (at >= k.at && at < k.at + k.size) found = p + (at - k.at);
		p += k.size;
	}
	return found;
}

static const char *merge(Copy *all_of, size_t *changed, size_t *sent) {
	const char *why = NULL;
	for (int i = 0; i < copies && !why; i++) {
		char *p = all_of[i].data, *part_from = ARENA + (i + 1) * PART;
		*sent += all_of[i].hello.bytes;
		for (uint64_t k = 0; k < all_of[i].hello.chunks && !why; k++) {
			Chunk c; memcpy(&c, p, sizeof c); p += sizeof c;
			int below = c.at < frame && c.at + c.size <= frame && c.at + (64 << 20) > frame; // a copy's own frames, sent for its reduction
			if (!below && c.at != part_from) for (size_t w = 0; w < c.size; w += 4) {
				uint32_t new; memcpy(&new, p + w, 4);
				uint32_t *here = (uint32_t *)(c.at + w);
				if (new == *here) continue;
				Page *of = page((uint32_t *)((uintptr_t)here & ~(uintptr_t)(PAGE - 1)));
				int half = here - of->at, other = of->owner[half] ? of->owner[half] : word == 8 ? of->owner[half ^ 1] : 0;
				if (other && other != i + 1) {
					static char said[80];
					snprintf(said, sizeof said, "copies %d and %d both changed the word at %p", other - 1, i, (void *)here);
					why = said; break;
				}
				of->owner[half] = i + 1; of->half[half] = new; ++*changed;
			}
			p += c.size;
		}
	}
	if (!why) for (int i = 0; i < copies; i++) { // what a copy allocated: at addresses only it used
		char *part_from = ARENA + (i + 1) * PART, *from = all_of[i].hello.used ? translate(&all_of[i], part_from) : NULL;
		if (from && all_of[i].hello.used > used[i + 1]) { memcpy(part_from + used[i + 1], from + used[i + 1], all_of[i].hello.used - used[i + 1]); used[i + 1] = all_of[i].hello.used; }
	}
	for (int i = 0; i < 1 << 14; i++) for (Page *p = table[i], *next; p; p = next) {
		if (!why) for (int w = 0; w < PAGE / 4; w++) if (p->owner[w]) p->at[w] = p->half[w];
		next = p->next; __libc_free(p); table[i] = NULL;
	}
	return why;
}

/* The regions. */

static void call(void (*to)(void *, int32_t, Micro *, ...), void *loc, int n, Micro *f, void **a) {
	to(loc, n, f, a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7], a[8], a[9], a[10], a[11], a[12], a[13], a[14], a[15], a[16], a[17], a[18], a[19], a[20], a[21], a[22], a[23]);
}

static int copy_here(int i) { snprintf(who, sizeof who, "mch_local%d@here", i); return i; }

static int split(void) { // -1 in the original, else this copy's number
	struct sockaddr_in any = {.sin_family = AF_INET, .sin_port = htons(port)};
	int one = 1;
	if (door < 0) {
		socklen_t size = sizeof original;
		struct sockaddr_in out = {.sin_family = AF_INET, .sin_port = htons(80)};
		inet_pton(AF_INET, local ? "127.0.0.1" : service, &out.sin_addr);
		int probe = socket(AF_INET, SOCK_DGRAM, 0);
		if (connect(probe, (void *)&out, sizeof out) || getsockname(probe, (void *)&original, &size)) return -2;
		close(probe);
		door = socket(AF_INET, SOCK_STREAM, 0);
		setsockopt(door, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
		if (local) any.sin_port = 0;
		if (bind(door, (void *)&any, sizeof any) || listen(door, MOST)) { close(door); door = -1; return -2; }
		size = sizeof any; getsockname(door, (void *)&any, &size);
		original.sin_port = any.sin_port;
	}
	if (!local) return machine_fork(round_number, copies);
	for (int i = 0; i < copies; i++) if (!fork()) return copy_here(i);
	return -1;
}

__attribute__((noinline)) void __kmpc_fork_call(void *loc, int32_t n, Micro *f, ...) {
	__typeof__(&__kmpc_fork_call) real = REAL(__kmpc_fork_call);
	void *a[24] = {0};
	va_list given; va_start(given, f);
	for (int i = 0; i < n && i < 24; i++) a[i] = va_arg(given, void *);
	va_end(given);
	if (!copies || in_region || n > 24 || too_many) return call((void *)real, loc, n, f, a);

	double called = now();
	frame = __builtin_dwarf_cfa();
	fflush(NULL); // or each copy would hold what was not out yet, and flush it as its own
	in_region = 1;
	FILE *random = fopen("/dev/urandom", "rb");
	if (!random || fread(&secret, sizeof secret, 1, random) != 1) abort();
	fclose(random);
	round_number = secret >> 34; // not a count: a second program on this machine would begin at 0 again, and be told that fork was made
	number = split();
as_a_copy:
	if (number >= 0) {
		close(door);
		pthread_t pulse;
		pthread_create(&pulse, NULL, live, NULL);
		part = number + 1;
		looped = 0;
		listen_in();
		track();
		call((void *)real, loc, n, f, a);
		tell(looped ? NULL : "a region with no loop to share out");
	}
	const char *why = number == -2 ? "no way to listen for the copies" : NULL;
	double split_at = now() - called;
	Copy *c = __libc_calloc(copies, sizeof *c);
	double limit = now() + 1e3 * (getenv("TRIBUTARY_LIMIT") ? atoi(getenv("TRIBUTARY_LIMIT")) : 900), lost = getenv("TRIBUTARY_LOST") ? atoi(getenv("TRIBUTARY_LOST")) : 3000;
	for (int i = 0; i < copies; i++) c[i].pulse = c[i].socket = -1, c[i].started = now();
	for (int here = 0, again = 0; !why && here < copies;) {
		struct pollfd wait[MOST + 1] = {{.fd = door, .events = POLLIN}};
		for (int i = 0; i < copies; i++) wait[i + 1] = (struct pollfd){.fd = c[i].pulse, .events = POLLIN};
		poll(wait, copies + 1, 200);
		if (now() > limit) { why = "the copies did not answer in time"; break; }
		for (int i = 0; i < copies; i++) if (c[i].pulse >= 0 && wait[i + 1].revents) {
			char some[64];
			if (recv(c[i].pulse, some, sizeof some, MSG_DONTWAIT) > 0) c[i].last = now();
			else { close(c[i].pulse); c[i].pulse = -1; c[i].last = now() - lost + 500; } // closed: it has half a second to be back
		}
		if (wait[0].revents) {
			int s = accept(door, NULL, NULL);
			struct timeval most = {2, 0};
			setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &most, sizeof most);
			Hello hello;
			Copy *of = NULL;
			if (all(s, &hello, sizeof hello, 0) && hello.secret == secret && hello.number < (uint32_t)copies) of = &c[hello.number];
			if (of && hello.alive) { if (of->pulse >= 0) close(of->pulse); of->pulse = s; of->last = now(); }
			else if (!of || of->state != WAITED_FOR) { all(s, "k", 1, 1); close(s); } // from a region that is over, or late with what another has answered: let it end
			else {
				of->hello = hello; of->socket = s; of->back = now();
				if (hello.refused) { why = of->hello.why; all(s, "k", 1, 1); break; }
				most.tv_sec = 5;
				setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &most, sizeof most);
				of->state = SENDING;
				pthread_create(&of->thread, NULL, hear, of);
			}
		}
		here = 0;
		for (int i = 0; i < copies; i++) {
			int state = __atomic_load_n(&c[i].state, __ATOMIC_ACQUIRE);
			if (state == HERE) { here++; continue; }
			if (state == SENDING) continue;
			double quiet = now() - (c[i].last ? c[i].last : c[i].started);
			if (state == WAITED_FOR && quiet < (c[i].last ? lost : lost + 20000)) continue; // a machine takes a while to start
			if (++again > 2 * copies + 2) { why = "copies keep breaking off"; break; }
			note("copy %d is lost, %.0f ms after the call; started again\n", i, now() - called);
			if (c[i].thread) pthread_join(c[i].thread, NULL);
			if (c[i].socket >= 0) close(c[i].socket);
			if (c[i].pulse >= 0) close(c[i].pulse);
			if (c[i].data && c[i].data != MAP_FAILED) munmap(c[i].data, c[i].hello.bytes + c[i].hello.chunks * sizeof(Chunk) + c[i].hello.said + PAGE);
			c[i] = (Copy){.pulse = -1, .socket = -1, .started = now(), .tries = c[i].tries + 1};
			if (local) { fflush(NULL); if (!fork()) { number = copy_here(i); goto as_a_copy; } }
			else {
				char text[96], body[64];
				snprintf(text, sizeof text, "/again?round=%d&number=%d&try=%d", round_number, i, c[i].tries);
				until(text, body, sizeof body);
			}
		}
	}
	for (int i = 0; i < copies; i++) if (c[i].thread) pthread_join(c[i].thread, NULL);
	double heard_at = now() - called;
	size_t changed = 0, sent = 0;
	if (!why) why = merge(c, &changed, &sent);
	if (!why && c[0].hello.reductions) { // once more here on one thread, with nothing to do but fold the copies' values in and store them
		for (int i = 0; i < copies; i++) if (c[i].hello.reductions != c[0].hello.reductions) abort();
		heard = c; phantom = 1;
		extern void __kmpc_push_num_threads(void *, int32_t, int32_t); extern int32_t __kmpc_global_thread_num(void *);
		((__typeof__(&__kmpc_push_num_threads))dlsym(RTLD_NEXT, "__kmpc_push_num_threads"))(loc, ((__typeof__(&__kmpc_global_thread_num))dlsym(RTLD_NEXT, "__kmpc_global_thread_num"))(loc), 1);
		call((void *)real, loc, n, f, a);
		phantom = 0;
	}
	double done = now() - called;
	if (!why) for (int i = 0; i < copies; i++) if (c[i].hello.said) {
		char *text = c[i].data + c[i].hello.bytes + c[i].hello.chunks * sizeof(Chunk);
		for (size_t at = 0; at < c[i].hello.said;) { ssize_t n = write(2, text + at, c[i].hello.said - at); if (n <= 0) break; at += n; }
	}
	note("region %d: %s%s; split %.0f ms, heard all %.0f ms, done %.0f ms; %zu bytes sent, %zu numbers of 4 bytes changed\n", regions, why ? "ran here: " : "merged", why ? why : "", split_at, heard_at, done, sent, changed);
	if (!local && number != -2) {
		char text[3900], body[64];
		int at = snprintf(text, sizeof text, "/done?round=%d&secret=%016llx&pid=%d&returned=%.0f&back=%.0f&merged=%.0f&wrong=0&copies=", round_number, (unsigned long long)secret, getpid(), split_at, heard_at, done);
		for (int i = 0; i < copies; i++) if (c[i].state == HERE) at += snprintf(text + at, sizeof text - at, "%d_%s_%016llx_%d_%.0f_%.0f,", i, c[i].hello.who, (unsigned long long)c[i].hello.secret, c[i].hello.pid, c[i].back - called, c[i].merged - called);
		until(text, body, sizeof body);
	}
	for (int i = 0; i < copies; i++) { if (c[i].socket >= 0) close(c[i].socket); if (c[i].pulse >= 0) close(c[i].pulse); if (c[i].data && c[i].data != MAP_FAILED) munmap(c[i].data, c[i].hello.bytes + c[i].hello.chunks * sizeof(Chunk) + c[i].hello.said + PAGE); }
	if (local) while (waitpid(-1, NULL, WNOHANG) > 0);
	__libc_free(c);
	heard = NULL;
	regions++;
	if (why) call((void *)real, loc, n, f, a); // nothing here has changed, so it can simply run
	in_region = 0;
}

/* Inside a region: each copy gets its share of a loop's iterations, and libomp shares that out among its threads. */

static int sharing(void) { return number >= 0 || phantom; }

#define SHARE(T, S) static int share_##T(T *from, T *to, S step) { /* 0 when it holds the loop's last iteration */ \
	looped = 1; \
	if (phantom) { *from = step > 0; *to = step > 0 ? 0 : 1; return 1; } \
	if (step > 0 ? *to < *from : *to > *from) return 0; \
	uint64_t trip = step > 0 ? ((uint64_t)*to - (uint64_t)*from) / (uint64_t)step + 1 : ((uint64_t)*from - (uint64_t)*to) / (uint64_t)-(int64_t)step + 1; \
	uint64_t first = (__uint128_t)trip * number / copies, end = (__uint128_t)trip * (number + 1) / copies; \
	T start = *from; \
	if (first == end) { *from = step > 0; *to = step > 0 ? 0 : 1; return 1; } \
	*from = start + (T)(first * (uint64_t)(int64_t)step); *to = start + (T)((end - 1) * (uint64_t)(int64_t)step); \
	return end != trip; }
SHARE(int32_t, int32_t) SHARE(uint32_t, int32_t) SHARE(int64_t, int64_t) SHARE(uint64_t, int64_t)

static __thread int not_last;
extern int omp_get_num_threads(void), omp_get_thread_num(void);
#define LOOPS(N, T, S) \
	void __kmpc_dispatch_init_##N(void *l, int32_t g, int32_t kind, T from, T to, S step, S chunk) { \
		if (sharing()) not_last = share_##T(&from, &to, step); \
		REAL(__kmpc_dispatch_init_##N)(l, g, kind, from, to, step, chunk); } \
	int32_t __kmpc_dispatch_next_##N(void *l, int32_t g, int32_t *last, T *from, T *to, S *step) { \
		int32_t more = REAL(__kmpc_dispatch_next_##N)(l, g, last, from, to, step); \
		if (sharing() && not_last && last) *last = 0; \
		return more; } \
	void __kmpc_for_static_init_##N(void *l, int32_t g, int32_t kind, int32_t *last, T *from, T *to, S *stride, S step, S chunk) { \
		int plain = kind & ~(3 << 29); /* without the monotonic marks */ \
		if (number >= 0 && plain == 33) { /* the program steps from chunk to chunk itself, to the end of the whole loop: deal the chunks to the threads of all copies */ \
			int64_t threads = (int64_t)REAL(omp_get_num_threads)() * copies, me = (int64_t)REAL(omp_get_num_threads)() * number + REAL(omp_get_thread_num)(); \
			uint64_t trip = step > 0 ? (*to < *from ? 0 : ((uint64_t)*to - (uint64_t)*from) / (uint64_t)step + 1) : (*to > *from ? 0 : ((uint64_t)*from - (uint64_t)*to) / (uint64_t)-(int64_t)step + 1); \
			if (chunk < 1) chunk = 1; \
			looped = 1; \
			if (last) *last = trip && (int64_t)((trip - 1) / chunk % threads) == me; \
			*from += (T)(me * chunk * step); *to = *from + (T)((chunk - 1) * step); *stride = (S)(threads * chunk * step); \
			return; } \
		if (number >= 0 && plain != 34) tell("a kind of static loop it does not know"); \
		int cut = sharing() ? share_##T(from, to, step) : 0; \
		REAL(__kmpc_for_static_init_##N)(l, g, kind, last, from, to, stride, step, chunk); \
		if (cut && last) *last = 0; }
LOOPS(4, int32_t, int32_t) LOOPS(4u, uint32_t, int32_t) LOOPS(8, int64_t, int64_t) LOOPS(8u, uint64_t, int64_t)

static int32_t reduce(int32_t got, int32_t n, void *data, void (*fold)(void *, void *)) {
	void **ours = data;
	if (phantom) {
		for (int i = 0; i < copies; i++) {
			void *theirs[REDUCTIONS];
			for (int k = 0; k < n; k++) if (!(theirs[k] = translate(&heard[i], heard[i].values[k]))) abort();
			fold(ours, theirs);
		}
		return got;
	}
	if (got == 2) tell("a reduction by atomics");
	if (got != 1) return got;
	if (reductions || n > REDUCTIONS) tell("more than one reduction in a region");
	reduction_at = (char *)((uintptr_t)__builtin_frame_address(0) & ~15ul);
	if ((char *)ours[0] < reduction_at || (char *)ours[0] >= frame) tell("a reduction off the main thread's stack");
	reductions = n;
	reduction_size = frame - reduction_at;
	reduction = __libc_malloc(reduction_size);
	memcpy(reduction, reduction_at, reduction_size);
	memcpy(values, ours, n * sizeof *values);
	return got;
}
void __kmpc_end_reduce_nowait(void *l, int32_t g, void *lock) { REAL(__kmpc_end_reduce_nowait)(l, g, lock); }
void __kmpc_end_reduce(void *l, int32_t g, void *lock) { REAL(__kmpc_end_reduce)(l, g, lock); }
int32_t __kmpc_reduce_nowait(void *l, int32_t g, int32_t n, size_t size, void *data, void (*fold)(void *, void *), void *lock) {
	int32_t got = REAL(__kmpc_reduce_nowait)(l, g, n, size, data, fold, lock);
	if (!sharing()) return got;
	got = reduce(got, n, data, fold);
	if (number >= 0 && got == 1) { REAL(__kmpc_end_reduce_nowait)(l, g, lock); return 0; } // the original stores it
	return got;
}
int32_t __kmpc_reduce(void *l, int32_t g, int32_t n, size_t size, void *data, void (*fold)(void *, void *), void *lock) {
	if (number >= 0) tell("a reduction that others wait for"); // it ends in a barrier
	return REAL(__kmpc_reduce)(l, g, n, size, data, fold, lock);
}

/* What needs the copies to meet, or to run once among them all. */
#define NOT_HERE(R, name, params, args, why) R name params { if (number >= 0) tell(why); return REAL(name) args; }
NOT_HERE(void, __kmpc_barrier, (void *l, int32_t g), (l, g), "a barrier inside a region")
NOT_HERE(int32_t, __kmpc_cancel_barrier, (void *l, int32_t g), (l, g), "a barrier inside a region")
NOT_HERE(int32_t, __kmpc_single, (void *l, int32_t g), (l, g), "a part for one thread")
NOT_HERE(int32_t, __kmpc_master, (void *l, int32_t g), (l, g), "a part for one thread")
NOT_HERE(int32_t, __kmpc_masked, (void *l, int32_t g, int32_t f), (l, g, f), "a part for one thread")
NOT_HERE(void, __kmpc_ordered, (void *l, int32_t g), (l, g), "an ordered loop")
NOT_HERE(void *, __kmpc_omp_task_alloc, (void *l, int32_t g, int32_t f, size_t a, size_t b, void *e), (l, g, f, a, b, e), "tasks")
NOT_HERE(void, __kmpc_sections_init, (void *l, int32_t g), (l, g), "sections")
