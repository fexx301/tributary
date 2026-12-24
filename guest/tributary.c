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

// Who calls is told by the return address, so none of these may be inlined into this file's own functions.
#pragma clang attribute push(__attribute__((noinline)), apply_to = function)
#include "memory.h"

#include "program.h"

#include "copy.h"

#include "deal.h"

#include "merge.h"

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

#include "loops.h"

#include "refused.h"

#pragma clang attribute pop
