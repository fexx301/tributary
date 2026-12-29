// Runs the parallel loops of a program built with Clang's OpenMP on copies of its machine, and merges what they wrote.
// LD_PRELOAD it beside the program's own libomp, which still runs each copy's share on all of that copy's processors.
// Set LD_BIND_NOW=1 too: a function linked at its first call would look like something the region wrote.
//
//   TRIBUTARY=2                     copies to make of the machine
//   TRIBUTARY_SERVICE=10.64.255.200 the host service. "fork" makes copies of the process instead, to test the merge
//   TRIBUTARY_WORD=4                two copies may change the two halves of 8 bytes: only for a program that changes no
//                                   8-byte number from several threads. Without it, 4-byte numbers side by side can collide
//   TRIBUTARY_LOST=3000             ms without a sign of life after which a copy is started again, from the same point
//   TRIBUTARY_LIMIT=900             seconds in which no copy gets on, after which the original runs the region itself
//   TRIBUTARY_HEIR=1                if the server of the program itself dies while its copies work, the program goes on in a new
//                                   machine from the same point, and the old machine is stopped for good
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
// barriers, single and master parts, tasks, regions in regions and the like are refused as they are met, and so is each atomic
// of the program's own code, since a lock can be made of one. A program with threads of its own, thread-local variables or shared
// mappings is left alone from the start.
//
// Not seen:
//   - how many threads had something to do, if a program counts them: two copies of four threads are eight, and each piece of a
//     loop that is dealt out is one more. Where a thread's share follows from their number, as in loops in chunks, a program that
//     knows the number stays at home
//   - a program that is right only with OMP_NUM_THREADS=1, where an iteration can go on from the one before. OpenMP programs
//     are to be right with any number of threads
//   - a number of 16 bytes changed by an atomic that is a plain instruction, as a compiler may make for a processor with AVX.
//     Those of libatomic are refused
//   - an atomic in assembly that says nothing of itself in the table of functions, if it changes the stack of main, or a page
//     that the loop has written to before
//   - what libc keeps for itself from one call to the next, unless refused.h has the call
//   - what a loop leaves in errno, if the main thread reads that after it
//   - what else runs on the machine, for the moment between a copy's waking and its stopping all that
// An iteration that waits for one of another copy, by plain loads and without a pause or yield, does so until TRIBUTARY_LIMIT.
// Then the region runs here.
// A sum of floating-point numbers is folded in the order of the copies, which may round differently from libomp's order, as
// that may from run to run.
//
// A copy says every 300 ms that it lives. One that stops, with its machine, its server or the network, is started again
// elsewhere: the original has not changed and deals it the same iterations, so the new one does the very same. The first
// whole answer for a number counts.
//
// To read it: __kmpc_fork_call, near the end of this file, is what happens at a region from start to end. merge.h comes next:
// it is what all the rest is there for. Then
//   copy.h     how a copy finds which pages it wrote, and is kept from doing anything else
//   atomics.h  where the program's atomics are, and how a copy stops at one
//   deal.h     how the iterations are dealt out, so that a lost copy's are done again and none twice
//   loops.h    what a loop is told in a copy, and how a reduction is folded
//   memory.h   the program's malloc and mmap, so that what copies allocate never overlaps
//   program.h  what the program is made of, and whether the library can follow it
//   refused.h  all that a region may not do on a copy
//   machine.h  the few calls to the host service
#define _GNU_SOURCE
#ifndef __NO_INLINE__
#define __NO_INLINE__ // else libc's header has a getline of its own
#endif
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
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/random.h>
#include <sys/resource.h>
#include <sys/shm.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <threads.h>
#include <ucontext.h>
#include <unwind.h>
#include "machine.h"

enum { MOST = 16, PORT = 7001, PAGE = 4096, REDUCTIONS = 64, IMAGES = 64, MAPS = 256, EARLY = 64, RUNTIMES = 24, SIGNALS = 64 };
#define ARENA ((char *)0x200000000000) // the program's own allocations: part 0 is the original's, part n+1 copy n's
#define PART (64ul << 30)
#define UP(n) (((n) + PAGE - 1) & ~(size_t)(PAGE - 1))

typedef void Micro(int32_t *, int32_t *, ...);
enum { ANSWERS, LIVES, WANTS }; // what a copy calls the original for
typedef struct {
	uint32_t number, pid, refused, reductions, what, asked;
	uint64_t secret, chunks, bytes, used, gone, late, said; // late: from which on it freed things after its reduction
	double worked;
	char who[104], why[64];
} Hello;
typedef struct { char *at; size_t size; } Chunk; // then its bytes. The last one is the stack at the reduction, if there was one
enum { WAITED_FOR, SENDING, HERE, BROKE_OFF };
enum { REFUSED = 2, UNKNOWN = 3 }; // how a trial ends that has no time to tell
typedef struct {
	Hello hello; char *data; char *values[REDUCTIONS]; double back, merged; int socket; pthread_t thread;
	int state;             // the thread that hears its answer sets the last two
	int pulse, tries;      // the connection it says it lives on, or -1; how often it was started
	double started, last;  // when it was asked for, and the last sign of life
	int taken;             // the fold changed what it holds, so some of that may be the program's now
} Copy;
typedef struct { char *from, *to; } Range;

static int copies, local, stats, port = PORT, word = 8;
static const char *off;                 // why the library leaves this program alone, once it does
static int number = -1, in_region, phantom, rehearsing, trying; // number: in a copy, its own
static volatile int looped;
static char *frame, *stack_top;         // the program's frames on the main thread's stack
// Written data of the program and its libraries; the code of what runs it; of libc and of this library among that; of libstdc++; what the
// program mapped
static Range image[IMAGES], runtime[RUNTIMES], libc, self, cxx, map[MAPS];
static int images, runtimes, maps;
static unsigned long long loaded;       // how many objects the loader had loaded by then
static char *early[EARLY]; static int earlies, started; // who allocated before this library started
static size_t used[MOST + 1], used_before[MOST + 1];
static int part;
static pthread_mutex_t arena_lock = PTHREAD_MUTEX_INITIALIZER;
static struct sockaddr_in original;
// Round_number: names a fork to the host service, new for each region of each program
static int door = -1, regions, round_number;
static Copy *heard;                     // in the original, while it folds a reduction
static char boot[37];
static int asked, sets;         // the program knows how many threads there are: ASKED by a call, or it set the number itself, or READ it
enum { ASKED = 1, READ = 2 };   // in the environment. That it may only have looked whether it is there, as G'MIC does
extern void omp_set_num_threads(int), omp_get_schedule(int *, int *), omp_set_schedule(int, int);
static __thread int pushed, bound;               // a num_threads or proc_bind clause the program gave for its next region

#define REAL(name) ({ static __typeof__(&name) real; if (!real) real = (__typeof__(&name))dlsym(RTLD_NEXT, #name); real; })
#define note(...) do { if (stats) fprintf(stderr, "tributary: " __VA_ARGS__); } while (0)

static _Noreturn void tell(const char *refused);
#define GETS_ON "w" // a copy's sign of life if it has taken more work since the last
static uint64_t taken(void);

// Who calls is told by the return address, so none of these may be inlined into this file's own functions.
#pragma clang attribute push(__attribute__((noinline)), apply_to = function)
#include "memory.h"

#include "atomics.h"

#include "program.h"

#include "copy.h"

static int in_pieces;           // the region holds one plain loop, which is dealt out in pieces
static uint64_t pieces_wanted;  // how many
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
static double setting(const char *name, double usual) { const char *given = getenv(name); return given ? atoi(given) : usual; }
static void nothing(int32_t *g, int32_t *b, ...) {}
static void *no_work(void *unused) { return unused; }

// A static loop gives each thread one stretch of iterations, and a program may count on that: what it keeps for itself goes
// from one to the next. But some stretches take longer, and then all wait for one thread. So if such a loop is all there is in
// the region, it is cut into many stretches, and the whole region is run anew for each, as one more thread would run it.
enum { PIECES = 16 }; // for each thread of each copy, or fewer if a thread has much to do before its loop
static int static_loops, other_loops, folds;
static __thread uint64_t piece, piece_of;
static int take_turn(uint64_t *first, uint64_t *last);
static void deal_pieces(void);
static uint64_t pieces_agreed(void);
static uint64_t rehearsed_path; static __thread uint64_t path; // which loops a thread came to, in turn
static void met(void *caller) { path = (path ^ (uintptr_t)caller) * 0x9e3779b97f4a7c15 + 1; }
static struct { Micro *f; void **a; } whole;
static int threads, schedule[2]; // that a region gets in the original, without a clause of its own, and for its loops with schedule(runtime)
// How an ARM processor rounds, and whether it takes very small numbers for 0, each thread keeps for itself and not in memory, so no
// merge finds it. On x86-64 libomp puts it back at the end of each region
static uint64_t rounding(void) {
	uint64_t is = 0;
#if defined __aarch64__
	__asm__ volatile("mrs %0, fpcr" : "=r"(is));
#endif
	return is;
}
// The region on one thread of a copy: it must come to the loops the rehearsal came to, or some copy left out a share that no
// other does
static void followed(int32_t *g, int32_t *b, ...) {
	void **a = whole.a;
	uint64_t last;
	const uint64_t rounded = rounding();
	if (in_pieces) deal_pieces();
	do {
		if (in_pieces) {
			if (!take_turn(&piece, &last)) break;
			piece_of = pieces_agreed();
		}
		path = 0;
		((void (*)(int32_t *, int32_t *, ...))whole.f)(g, b, SOME(0), SOME(64), SOME(128), SOME(192));
		if (!rehearsing && path != rehearsed_path) tell("a region whose loops depend on what its loops find");
	} while (in_pieces);
	if (rounding() != rounded) tell("a region that changes how numbers are rounded");
	piece_of = 0;
	if (rehearsing) rehearsed_path = path;
}

void __kmpc_push_num_threads(void *l, int32_t g, int32_t n) {
	if (copies && PROGRAMS()) pushed = n;
	REAL(__kmpc_push_num_threads)(l, g, n);
}
void __kmpc_push_proc_bind(void *l, int32_t g, int32_t kind) {
	if (copies && PROGRAMS()) bound = 1;
	REAL(__kmpc_push_proc_bind)(l, g, kind);
}
static void on_one_thread(void *loc) { REAL(__kmpc_push_num_threads)(loc, REAL(__kmpc_global_thread_num)(loc), 1); }

static struct { Fork *real; void *loc; int n; Micro *f; void **a; ucontext_t back, there; } job;
static void on_the_side(void) { on_one_thread(job.loc); call(job.real, job.loc, job.n, job.f, job.a); }
// The region once more, for its reduction alone, on a stack of its own: the main one is then free for the copies' values at the
// addresses they had
static int fold_them(Fork *real, void *loc, int n, Micro *f, void **a) {
	struct rlimit most; getrlimit(RLIMIT_STACK, &most);
	size_t size = (most.rlim_cur < PART ? most.rlim_cur : PART) + (1 << 20);
	char *stack =
		(char *)syscall(SYS_mmap, NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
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
	for (int i = 0; i < tracking; i++)
		if (memchr(written[i], 1, (tracked[i].to - tracked[i].from) / PAGE)) tell("a region that writes outside its loops");
	// What a thread allocates for itself is no write yet: nobody else can come to it, unless its address is written somewhere
	// that is watched.
	if (memcmp(kept, frame, frames)) tell("a region that writes outside its loops");
}

static pid_t made[4 * MOST]; static int mades; // the copies of this region that are processes
// Which start of the machine this is: Linux makes it up once, and a copy has it in its memory. So who still has a copy's can tell
// a machine that went down from one where the program has ended. Empty if no other original is wanted
static void read_boot(void) {
	FILE *f = getenv("TRIBUTARY_HEIR") ? fopen("/proc/sys/kernel/random/boot_id", "re") : NULL;
	if (f) { if (fscanf(f, "%36s", boot) != 1) boot[0] = 0; fclose(f); }
}
static int copy_here(int i) { snprintf(who, sizeof who, "mch_local%d@here", i); return i; }

// This copy's number, or in the original -1; -2 if no copies can be had, and -3 if they could not answer
static int split(double limit) {
	struct sockaddr_in any = {.sin_family = AF_INET, .sin_port = htons(port)};
	static int owner;
	int one = 1;
	if (owner != getpid()) door = -1, owner = getpid(); // a child the program made must not answer at its parent's door
	struct sockaddr_in still; socklen_t length = sizeof still;
	// The program has closed it
	if (door >= 0 && (getsockname(door, (void *)&still, &length) || still.sin_port != original.sin_port)) door = -1;
	if (door < 0) {
		socklen_t size = sizeof any;
		if (local) {
			original.sin_family = AF_INET;
			original.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
		} else
			original = own_address();
		if (!original.sin_family) return -3;
		door = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
		setsockopt(door, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
		if (local) any.sin_port = 0;
		if (bind(door, (void *)&any, sizeof any) || listen(door, 64)) { close(door); door = -1; return -3; }
		getsockname(door, (void *)&any, &size);
		original.sin_port = any.sin_port;
	}
	if (!local) {
		const in_port_t open = original.sin_port;
		original = own_address(); // it may be another than at the last region: the program can have gone on in another machine
		original.sin_port = open;
		if (!boot[0]) read_boot();
		out_of_the_group(1);
		int is = machine_fork(round_number, copies, limit);
		if (is < 0) out_of_the_group(0);
		if (is >= 0 && moved.s_addr) original.sin_addr = moved;
		return is;
	}
	for (int i = 0; i < copies; i++) if (!(made[mades++] = fork())) return copy_here(i);
	return -1;
}

extern const void *_Unwind_Find_FDE(const void *, void *bases[3]); // of libgcc
static const char *not_now(int n, Micro *f) { // why this region is not one to share out
	static int said;
	unsigned long long now_loaded = 0;
	if (off) { if (!said++) note("off: %s\n", off); return off; }
	void *unused[3];
	if (n > VARIABLES) return "more shared variables than it passes on";
	if (!_Unwind_Find_FDE((void *)f, unused)) return "code that was built without tables of its functions";
	// Which may count on what the iteration before left it. One that the user set to run on one thread is to be right on more
	if (pushed ? pushed == 1 : (sets && REAL(omp_get_max_threads)() == 1) || !REAL(omp_get_max_active_levels)()) return "a region for one thread";
	if (syscall(SYS_gettid) != getpid()) return "a region of another thread";
	struct rlimit most;
	if ((char *)&most > stack_top || (!getrlimit(RLIMIT_STACK, &most) && (size_t)(stack_top - (char *)&most) > most.rlim_cur))
		return "a region on a stack of the program's own";
	if (REAL(omp_get_num_teams)() > 1) return "a region of one of several teams";
	dl_iterate_phdr(count_loaded, &now_loaded);
	if (now_loaded != loaded) return off = "a library loaded since it started";
	return NULL;
}

// A signal the program handles would change its memory while copies start from it, or in a copy. It is kept until the region is
// over.
static struct sigaction kept_for[SIGNALS + 1]; static volatile sig_atomic_t came[SIGNALS + 1];
static void later(int sig) { came[sig] = 1; }
static void hold(int on) {
	struct sigaction wait = {.sa_handler = later, .sa_flags = SA_RESTART};
	for (int sig = 1; sig <= SIGNALS; sig++) {
		if (sig == SIGSEGV || sig == SIGBUS || sig == SIGFPE || sig == SIGILL || sig == SIGTRAP || sig == SIGABRT ||
			sig == SIGSYS || sig == SIGKILL || sig == SIGSTOP)
			continue;
		struct sigaction *was = &kept_for[sig];
		if (on) {
			if (!sigaction(sig, NULL, was) && was->sa_handler != SIG_DFL && was->sa_handler != SIG_IGN)
				sigaction(sig, &wait, NULL);
			else
				was->sa_handler = SIG_DFL;
		} else if (was->sa_handler != SIG_DFL) {
			sigaction(sig, was, NULL);
			if (came[sig]) came[sig] = 0, raise(sig);
		}
	}
}

// Whether a region is worth a fork is known once it has had one: its copies say how long they worked, and at home it would take
// as long as all of them together. One that took longer than that with its fork runs at home from then on, and is timed there:
// when it has grown long enough for a fork to pay, it gets one again.
typedef struct { Micro *f; double cost, at_home; int home, tried, refused; } Habit; // cost: ms that a fork of it took beyond the work
static double expected; // ms that the region would take at home, if that is known
#define NEVER 1e9       // or this, if it is only known that it takes long
static double learned; // what a fork cost last
// Before the first: more, the more memory the program has to bring along. Measured: 1.2 s for little, 4 to 6 s for 250 MB
static double usual(void) {
	long all = 0, held = 0;
	if (learned) return learned;
	if (local) return 5;
	FILE *f = fopen("/proc/self/statm", "re");
	if (!f || fscanf(f, "%ld %ld", &all, &held) != 2) held = 0;
	if (f) fclose(f);
	return 1200 + held * 4096.0 / 1e6 * 12;
}
enum { HABITS = 4096 };
static Habit habit[HABITS];
static Habit *habit_of(Micro *f) {
	size_t at = (uintptr_t)f * 0x9e3779b97f4a7c15 >> 52;
	for (size_t i = 0; i < HABITS; i++, at = (at + 1) % HABITS)
		if (habit[at].f == f || !habit[at].f) return habit[at].f = f, &habit[at];
	static Habit rest = {.home = 2, .tried = 1}; // shortcut: with more regions than that, the rest stay here
	return &rest;
}

// How long would the region take here? A child of the process tries some of its iterations, on one thread and here and there
// in the loop, and is thrown away with all it wrote. So a short region, or one that would be refused, does not cost a fork.
static double loop_began, loop_trip, loop_ran, estimate; static uint64_t trial_at, trial_n = 1;
static double trial(void *loc, Micro *f, void **a) { // ms, or -REFUSED, or -UNKNOWN
	int way[2], end = 0; double ms = -UNKNOWN, said[2]; int32_t g = REAL(__kmpc_global_thread_num)(loc), b = 0;
	if (pipe2(way, O_CLOEXEC)) return ms;
	pid_t child = syscall(SYS_clone, 0, 0, 0, 0, 0); // not fork(): libomp would begin anew in it
	if (!child) {
		double from = now(), sum = 0; int n = 0;
		number = 0; trying = 1; frame = NULL;
		listen_in();
		stop_at_atomics();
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
		double said[2] = {sum, asked};
		sys(SYS_write, way[1], (long)said, sizeof said, 0, 0, 0);
		sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
	}
	close(way[1]);
	if (child > 0) {
		struct pollfd wait = {way[0], POLLIN, 0};
		if (poll(&wait, 1, 1000) == 0) ms = NEVER; // it takes longer than that for a few iterations, or waits for one of another thread
		else if (read(way[0], said, sizeof said) == sizeof said) {
			ms = said[0] / (pushed ? pushed : REAL(omp_get_max_threads)());
			asked |= (int)said[1];
		}
		kill(child, SIGKILL);
		waitpid(child, &end, __WALL);
		if (ms == -UNKNOWN && WIFEXITED(end) && WEXITSTATUS(end) == REFUSED) ms = -REFUSED;
	}
	close(way[0]);
	return ms;
}

// One call of a region, and when it was made
typedef struct { Fork *real; void *loc; int n; Micro *f; void **a; double called; } Region;
static void run_here(const Region *r) { call(r->real, r->loc, r->n, r->f, r->a); }

static int stays_here(Habit *known, const Region *r) { // whether a fork would not pay, or be refused
	static double first, spent; // ms: a program of many regions must not spend its time on trials
	if (!first) first = r->called;
	if (!known->tried++ && spent > 500 + (r->called - first) / 20) known->home = 1, known->cost = usual();
	else if (known->tried == 1) {
		double ms = trial(r->loc, r->f, r->a), cost = usual();
		spent += now() - r->called;
		if (ms > 0) known->at_home = ms;
		if (ms == -REFUSED) {
			known->home = 2; // for good
			note("a region of this program cannot be shared out, and stays here\n");
		} else if (ms >= 0 && ms * (copies - 1) / copies < cost) {
			known->home = 1; known->cost = cost;
			note("a region of this program takes about %.0f ms, and a fork about %.0f ms: it stays here\n", ms, cost);
		}
	}
	expected = known->at_home;
	return known->home;
}

static _Noreturn void be_a_copy(const Region *r) { // from the moment it wakes to its answer
	if (!local) {
		signal(SIGHUP, SIG_IGN); // its terminal, if it had one, is not there: see out_of_the_group()
		kill(-1, SIGSTOP); // what else ran on the machine was copied too, and must not do its work twice
	}
	hang_up(door);
	pthread_t pulse;
	pthread_create(&pulse, NULL, live, NULL);
	part = number + 1;
	looped = 0;
	listen_in();
	if (local) REAL(omp_set_num_threads)(threads), REAL(omp_set_schedule)(schedule[0], schedule[1]); // libomp begins anew in a copy of a process
	// Libomp starts its threads, and itself in a copy of a process, before it is shut in too
	call(r->real, r->loc, 0, nothing, r->a);
	track();
	stop_at_atomics();
	static char open[64];
	errno = 0;
	if (!shut_in()) { snprintf(open, sizeof open, "no way to shut it in (error %d)", errno); tell(open); }
	double rehearsed_at = now();
	rehearse(r->real, r->loc, r->n, r->f, r->a);
	double before_loop = now() - rehearsed_at; // ms that a thread needs for what comes before its loop, and again for each piece
	double most = 20 + expected / copies / 50; // no more than a fiftieth of the time, for that
	int each = before_loop * PIECES < most ? PIECES : before_loop < most ? most / before_loop : 1;
	// To the program each piece is one thread more. It cannot tell, unless it knows how many there should be
	in_pieces = static_loops == 1 && !other_loops && !folds && !(asked & ASKED) && !pushed;
	gone_n = 0;
	pieces_wanted = (uint64_t)each * copies * (pushed ? pushed : REAL(omp_get_max_threads)());
	if (pushed) REAL(__kmpc_push_num_threads)(r->loc, REAL(__kmpc_global_thread_num)(r->loc), pushed);
	began = now();
	call(r->real, r->loc, 0, followed, r->a);
	tell(NULL);
}

// A copy calls: that it lives, for more work, or with its answer. Says why the region has to run here, if it has to
static const char *answer_the_door(Copy *c) {
	int s = accept4(door, NULL, NULL, SOCK_CLOEXEC);
	struct timeval most = {0, 500000}; // one that calls and says nothing must not keep the others waiting: a copy calls again
	setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &most, sizeof most);
	Hello hello;
	Copy *of = NULL;
	if (all(s, &hello, sizeof hello, 0) && hello.secret == secret && hello.number < (uint32_t)copies) of = &c[hello.number];
	if (of && hello.what == WANTS) {
		deal(s, hello.number);
		hang_up(s);
	} else if (of && hello.what == LIVES) {
		if (of->pulse >= 0) hang_up(of->pulse);
		of->pulse = s; of->last = now();
		all(s, &secret, sizeof secret, 1);
	} else if (!of || of->state != WAITED_FOR) { // from a region that is over, or late with what another has answered: let it end
		all(s, "k", 1, 1);
		hang_up(s);
	} else {
		of->hello = hello; of->socket = s; of->back = now();
		asked |= hello.asked;
		if (hello.refused) { all(s, "k", 1, 1); return of->hello.why; }
		if (!room_for(size_of(&hello))) return "too little memory for what the copies wrote";
		most = (struct timeval){5, 0};
		setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &most, sizeof most);
		of->state = SENDING;
		pthread_create(&of->thread, NULL, hear, of);
	}
	return NULL;
}

static void start_again(Copy *c, int i, const Region *r) { // from the same point, so it does the very same
	note("copy %d is lost, %.0f ms after the call; started again\n", i, now() - r->called);
	drop(&c[i]);
	c[i] = (Copy){.pulse = -1, .socket = -1, .started = now(), .tries = c[i].tries + 1};
	if (local) {
		fflush(NULL);
		if (!(made[mades++] = fork())) { number = copy_here(i); be_a_copy(r); }
		return;
	}
	char text[96], body[64];
	snprintf(text, sizeof text, "/again?round=%d&number=%d&try=%d", round_number, i, c[i].tries);
	until(text, body, sizeof body, 10000);
}

// Waits until each number has answered. Says why the region has to run here, if it has to
static const char *hear_all(Copy *c, const Region *r, double limit) {
	double lost = setting("TRIBUTARY_LOST", 3000), checked = now(), got_on = now(); // the last: when a copy last took more work, or sent some
	const char *why = NULL;
	// Of a loop that is not dealt out no copy can say that. But if it is known how long it takes here, that is worth waiting for, and as long again
	if (expected < NEVER && limit < 2 * expected) limit = 2 * expected;
	for (int here = 0, again = 0; here < copies;) {
		struct pollfd wait[MOST + 1] = {{.fd = door, .events = POLLIN}};
		for (int i = 0; i < copies; i++) wait[i + 1] = (struct pollfd){.fd = c[i].pulse, .events = POLLIN};
		poll(wait, copies + 1, 200);
		if (now() - got_on > limit) return "the copies did not answer in time";
		for (int i = 0; i < copies; i++) if (c[i].pulse >= 0 && wait[i + 1].revents) {
			char some[64];
			ssize_t n = recv(c[i].pulse, some, sizeof some, MSG_DONTWAIT);
			if (n > 0) {
				c[i].last = now();
				if (memchr(some, *GETS_ON, n)) got_on = c[i].last;
			} else {
				hang_up(c[i].pulse);
				c[i].pulse = -1;
				c[i].last = now() - lost + 500;
			} // closed: it has half a second to be back
		}
		if (wait[0].revents && (why = answer_the_door(c))) return why;

		int silent = 0;
		for (int i = 0; i < copies; i++) silent += c[i].state == WAITED_FOR && !c[i].last && !c[i].tries;
		// The original went on as soon as its point was taken: the copies may yet turn out not to come
		if (silent && !local && now() - checked > 1000) {
			char text[64], body[160];
			checked = now();
			snprintf(text, sizeof text, "/role?round=%d", round_number);
			if (ask(text, body, sizeof body) >= 0 && !strcmp(body, "failed")) return "no copies could be had";
		}

		here = 0;
		for (int i = 0; i < copies; i++) {
			int state = __atomic_load_n(&c[i].state, __ATOMIC_ACQUIRE);
			if (state == HERE) { here++; continue; }
			if (state == SENDING) { got_on = now(); continue; }
			double quiet = now() - (c[i].last ? c[i].last : c[i].started);
			if (state == WAITED_FOR && quiet < (c[i].last ? lost : lost + 20000)) continue; // a machine takes a while to start
			if (++again > 2 * copies + 2) return "copies keep breaking off";
			start_again(c, i, r);
		}
	}
	return NULL;
}

static void pass_on(const Copy *c) { // what a copy said on standard error
	for (size_t at = 0; at < c->hello.said;) {
		ssize_t wrote = write(2, c->data + size_of(&c->hello) - c->hello.said + at, c->hello.said - at);
		if (wrote <= 0) break;
		at += wrote;
	}
}

// What a copy freed of the original's, and of its own after its reduction. Shortcut: if the fold took something out of that, such as the nodes
// of a list, all of it stays allocated: which of it the program has now, nobody can say
static void free_theirs(const Copy *c) {
	for (uint64_t i = 0; i < (c->taken ? c->hello.late : c->hello.gone); i++) {
		void *block = freed_by(c, i);
		if (mine(block)) let_go(block);
	}
}

// One of these copies may stay for some regions, to see it if this server dies between two. It takes the server to live as long as
// its connection does, so those are not closed until the service has others stay. Nobody reads what comes on them: Linux answers
static void watched_by(Copy *c) {
	static int kept[MOST], keeps;
	while (keeps--) { // unless the program has closed it, and the number is a file of its own now
		struct sockaddr_in at; socklen_t size = sizeof at;
		if (!getsockname(kept[keeps], (void *)&at, &size) && at.sin_family == AF_INET && at.sin_port == original.sin_port) hang_up(kept[keeps]);
	}
	keeps = 0;
	for (int i = 0; i < copies; i++) if (c[i].pulse >= 0) kept[keeps++] = c[i].pulse, c[i].pulse = -1;
}

// To the host service, which checks it and clears the copies away
static int report(const Copy *c, int merged, double called, double split_at, double heard_at, double done) {
	char text[3900], body[64];
	int at = snprintf(text, sizeof text,
		"/done?round=%d&secret=%016llx&pid=%d&returned=%.0f&back=%.0f&merged=%.0f&wrong=0&watch=%d&copies=", round_number,
		(unsigned long long)secret, getpid(), split_at, heard_at, done, merged && boot[0]);
	for (int i = 0; i < copies; i++)
		if (c[i].state == HERE)
			at += snprintf(text + at, sizeof text - at, "%d_%s_%016llx_%d_%.0f_%.0f,", i, c[i].hello.who,
				(unsigned long long)c[i].hello.secret, c[i].hello.pid, c[i].back - called, c[i].merged - called);
	return until(text, body, sizeof body, 10000) && !strcmp(body, "watch"); // a service that is gone holds nothing up
}

// Where a program built with Clang comes to at each parallel region.
__attribute__((noinline)) void __kmpc_fork_call(void *loc, int32_t n, Micro *f, ...) {
	// Shortcut: more than libomp's own Fortran limit, and never met
	if (n > VARIABLES) { fprintf(stderr, "tributary: a region with %d shared variables\n", n); abort(); }
	void *a[VARIABLES] = {0};
	va_list given; va_start(given, f);
	for (int i = 0; i < n; i++) a[i] = va_arg(given, void *);
	va_end(given);
	const Region region = {(Fork *)REAL(__kmpc_fork_call), loc, n, f, a, now()}, *r = &region;

	// Does it stay here?
	if (number >= 0) tell("a region inside a region");
	if (!copies || in_region || not_now(n, f)) { run_here(r); pushed = bound = 0; return; }
	REAL(omp_get_schedule)(&schedule[0], &schedule[1]);
	threads = REAL(omp_get_max_threads)(); // and libomp reads what it needs of the system now, not in a copy or a trial
	static int always = -1;
	if (always < 0) always = getenv("TRIBUTARY_ALWAYS") != NULL;
	Habit *known = always || copies < 2 ? NULL : habit_of(f);
	in_region = 1;
	if (known && stays_here(known, r)) {
		double from = now();
		run_here(r);
		if (known->home == 1 && now() - from > 1.2 * known->cost * copies / (copies - 1)) known->home = 0;
		in_region = pushed = bound = 0;
		return;
	}

	// The fork. All copies come out of split() too, each with its number.
	frame = __builtin_dwarf_cfa();
	fflush(NULL); // or each copy would hold what was not out yet, and flush it as its own
	give_back();
	FILE *random = fopen("/dev/urandom", "rb");
	if (!random || fread(&secret, sizeof secret, 1, random) != 1) abort();
	fclose(random);
	// Not a count: a second program on this machine would begin at 0 again, and be told that fork was made
	round_number = secret >> 34;
	givens = 0; memset(dealt, 0, sizeof dealt); memset(agreed, 0, sizeof agreed);
	hold(1);
	// With the first thread that a process starts, libc marks each open FILE. That has to be here, and not in every copy
	static int marked; pthread_t t;
	if (!marked++ && !pthread_create(&t, NULL, no_work, NULL)) pthread_join(t, NULL);
	double limit = 1e3 * setting("TRIBUTARY_LIMIT", 900);
	number = split(limit);
	if (number >= 0) be_a_copy(r);

	// The original waits: its memory stays what every copy started from.
	double split_at = now() - r->called;
	Copy *c = __libc_calloc(copies, sizeof *c);
	for (int i = 0; i < copies; i++) c[i].pulse = c[i].socket = -1, c[i].started = now();
	const char *why = number == -2 ? "no copies could be had"
		: number == -3             ? "no way to listen for the copies"
								   : hear_all(c, r, limit);
	for (int i = 0; i < copies; i++) if (c[i].thread) { pthread_join(c[i].thread, NULL); c[i].thread = 0; }
	double heard_at = now() - r->called;

	// The merge: all of it, or nothing.
	size_t pages = 0, sent = 0;
	for (int i = 0; i < copies && !why; i++)
		if (c[i].hello.reductions != c[0].hello.reductions) why = "copies that reduced different things";
	double merging = now();
	if (!why) why = merge(c, &pages, &sent);
	merging = now() - merging;
	if (!why) {
		heard = c;
		// Libomp keeps a clause for the next region it sees
		if (!c[0].hello.reductions) { if (pushed || bound) call(r->real, loc, 0, nothing, a); }
		else if (!fold_them(r->real, loc, n, f, a)) { fprintf(stderr, "tributary: no memory for a reduction\n"); abort(); }
		heard = NULL;
		for (int i = 0; i < copies; i++) pass_on(&c[i]), free_theirs(&c[i]);
	}
	double done = now() - r->called, work = 0;
	note("region %d: %s%s; split %.0f ms, heard all %.0f ms, merged in %.0f ms, done %.0f ms; %zu bytes sent, %zu pages\n",
		regions, why ? "ran here: " : "merged", why ? why : "", split_at, heard_at, merging, done, sent, pages);

	// Did it pay?
	for (int i = 0; i < copies; i++) work += c[i].hello.worked;
	if (!why && copies > 1) learned = done - work / copies;
	if (known && !why) known->at_home = work;
	if (known && !why && done > work) {
		known->home = 1; known->cost = learned;
		note("region %d: from now on it runs here, where it takes about %.0f ms, and a fork costs %.0f ms\n", regions, work,
			known->cost);
	}

	if (known && !why) known->refused = 0;
	else if (known && number > -2 && strcmp(why, "no copies could be had") && ++known->refused == 2) {
		known->home = 2;
		note("region %d: refused twice, so from now on it stays here\n", regions);
	}

	if (!local && number != -3 && report(c, !why, r->called, split_at, heard_at, done) && !why && boot[0]) watched_by(c);
	for (int i = 0; i < copies; i++) drop(&c[i]);
	while (mades) if (made[--mades] > 0) kill(made[mades], SIGKILL), waitpid(made[mades], NULL, 0);
	hold(0);
	number = -1;
	if (why) run_here(r); // nothing here has changed, so it can simply run
	__libc_free(c);
	regions++;
	in_region = pushed = bound = 0;
}

#include "loops.h"

#include "refused.h"

#pragma clang attribute pop
