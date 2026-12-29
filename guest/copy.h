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
#if defined __x86_64__
	char *by = (char *)((ucontext_t *)context)->uc_mcontext.gregs[REG_RIP];
#else
	char *by = (char *)((ucontext_t *)context)->uc_mcontext.pc;
#endif
	if (closed) { // this library may note in a freed block which one is next
		if (!within(by, &self, 1)) tell("a region that writes after its reduction");
		if (at >= own_from && at < own_from + closed) { sys(SYS_mprotect, (long)at & ~(PAGE - 1l), PAGE, PROT_READ | PROT_WRITE, 0, 0, 0); return; }
	}
	for (int i = 0; i < tracking; i++) if (at >= tracked[i].from && at < tracked[i].to) {
		int is_atomic = 0; // in assembly that no table tells of, there is no breakpoint on it
		if (!within(by, runtime, runtimes) && !within(by, &cxx, 1) && instruction((uint8_t *)by, &is_atomic, NULL) && is_atomic && noted((uint8_t *)by) < 0) tell(by_others);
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
	own_from = ARENA + part * PART + used[part];
	memset(freed, 0, sizeof freed); memset(near, 0, sizeof near); // and what it frees of that it may use again, but not what the original had freed
	for (int i = 0; i < images; i++) tracked[tracking++] = image[i];
	for (int i = 0; i < maps; i++) tracked[tracking++] = map[i];
	// What earlier copies allocated is anyone's to write now
	for (int i = 0; i <= MOST; i++)
		if ((used_before[i] = used[i])) tracked[tracking++] = (Range){ARENA + i * PART, ARENA + i * PART + UP(used[i])};
	for (int i = 0; i < tracking; i++) {
		written[i] = __libc_calloc((tracked[i].to - tracked[i].from) / PAGE, 1);
		if (!written[i] || syscall(SYS_mprotect, tracked[i].from, tracked[i].to - tracked[i].from, PROT_READ))
			tell("memory it cannot watch");
	}
}

// The original folds what the copy's loops add up to, and finds it as it is at the end of the region. But before that the copy's threads throw
// away their private variables, of which the reduction is one, and what a destructor may do to what it holds nobody knows
static void close_up(void) {
	const size_t all = UP(ARENA + part * PART + used[part] - own_from);
	__atomic_store_n(&closed, all ? all : 1, __ATOMIC_RELEASE); // first: another thread may be freeing just now
	for (int i = 0; i < tracking; i++) if (syscall(SYS_mprotect, tracked[i].from, tracked[i].to - tracked[i].from, PROT_READ)) tell("memory it cannot watch");
	if (all && syscall(SYS_mprotect, own_from, all, PROT_READ)) tell("memory it cannot watch");
}

/* In a copy: what it says, and that it does nothing else. */

static int said_out = -1, said_err = -1;
static uint64_t files_before;
extern FILE *_IO_list_all;

static uint64_t files(void) { // changes when an open FILE is read, written or opened, buffered or not
	uint64_t h = 0;
	for (FILE *f = _IO_list_all; f; f = f->_chain) if (f != stdout && f != stderr)
			h = (h ^ (uintptr_t)f ^ (uintptr_t)f->_IO_read_ptr << 7 ^ (uintptr_t)f->_IO_write_ptr << 13 ^
					(uint64_t)f->_flags << 40) *
				0x9e3779b97f4a7c15;
	return h;
}

static void trapped(int sig, siginfo_t *info, void *context) {
	static char text[64];
	snprintf(text, sizeof text, "system call %d inside a region", info->si_syscall);
	tell(text);
}

// The calls a computation makes, and libomp and malloc for it, and no other: else SIGSYS. This library's own are let through
static int shut_in(void) {
	static const int let[] = {SYS_futex, SYS_sched_yield, SYS_nanosleep, SYS_clock_nanosleep, SYS_clock_gettime, SYS_clock_getres,
		SYS_gettimeofday, SYS_getpid, SYS_gettid, SYS_sched_getaffinity, SYS_sched_setaffinity, SYS_getcpu, SYS_mmap, SYS_munmap,
		SYS_mprotect, SYS_madvise, SYS_mremap, SYS_brk, SYS_rt_sigprocmask, SYS_rt_sigreturn, SYS_sigaltstack, SYS_clone,
		SYS_clone3, SYS_set_robust_list, SYS_rseq, SYS_exit, SYS_restart_syscall, SYS_membarrier};
	// To standard output and error, which are kept
	static const int let_out[] = {SYS_write, SYS_writev, SYS_lseek, SYS_fstat, SYS_newfstatat, SYS_ioctl};
	enum { N = sizeof let / sizeof *let, M = sizeof let_out / sizeof *let_out };
	struct sock_filter f[2 * N + 2 * M + 20]; int n = 0;
	uint64_t from = (uintptr_t)self.from, to = (uintptr_t)self.to;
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
	// The kernel may have no room for a filter just now
	for (int tries = 0; tries < 100; tries++, usleep(2000))
		if (!syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC, &program)) return 1;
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
	const int heir = boot[0] != 0;
	double reached = now();
	uint64_t had, has = 0; // what it had taken of its loops at its last sign of life, and has now
	for (;; usleep(50000)) {
		int s = dial(&original, 2000), most = 3000, open = s >= 0; // a port that is open is a program that lives
		uint64_t theirs = 0;
		if (s >= 0) {
			// A server that is off refuses nothing, and what is sent there would wait for a quarter of an hour
			sys(SYS_setsockopt, s, IPPROTO_TCP, TCP_USER_TIMEOUT, (long)&most, sizeof most, 0);
			// With an heir the program can have begun anew at that address, on the same port: who does not know the secret is not
			// the original
			if (all(s, &hello, sizeof hello, 1) && (!heir || (all(s, &theirs, sizeof theirs, 0) && theirs == secret)))
				do { reached = now(); usleep(300000); had = has; has = taken(); } while (all(s, has != had ? GETS_ON : "l", 1, 1));
			hang_up(s);
		}
		if (local && sys(SYS_getppid, 0, 0, 0, 0, 0, 0) == 1) sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
		// The program was ended, or its machine; if not, it has long given this number to another. Or its server died, and an
		// heir is to go on in its place: the service finds out which, and clears this copy away if it is no longer needed
		if (local || now() - reached < (heir ? 3000 : 30000)) continue;
		char path[128], body[16];
		if (heir) snprintf(path, sizeof path, "/heir?round=%d&copies=%d&boot=%s&open=%d", round_number, copies, boot, open);
		else snprintf(path, sizeof path, "/alone?round=%d", round_number);
		ask(path, body, sizeof body);
		usleep(heir ? 500000 : 1000000);
	}
	return unused;
}

static char *reduction, *reduction_at, *values[REDUCTIONS]; static size_t reduction_size; static int reductions;

static int blank(const char *page) {
	const uint64_t *w = (const uint64_t *)page;
	for (int i = 0; i < PAGE / 8; i++) if (w[i]) return 0;
	return 1;
}
static int put(int s, void *at, size_t size) { Chunk c = {at, size}; return all(s, &c, sizeof c, 1) && all(s, at, size, 1); }

static _Noreturn void tell(const char *refused) { // sends what this copy did, or why it did not, and ends it
	static pthread_mutex_t once = PTHREAD_MUTEX_INITIALIZER;
	static __thread int telling;
	if (trying) sys(SYS_exit_group, REFUSED, 0, 0, 0, 0, 0);
	// It went wrong in here: the original hears nothing, and in the end runs the region itself
	if (telling++) sys(SYS_exit_group, 1, 0, 0, 0, 0, 0);
	pthread_mutex_lock(&once);
	if (!refused) {
		if (files() != files_before) refused = "a file used inside a region";
		else {
			fflush(stdout); fflush(stderr);
			if (sys(SYS_lseek, said_out, 0, SEEK_END, 0, 0, 0) > 0) refused = "standard output written inside a region";
		}
	}
	Hello hello = {.number = number, .pid = getpid(), .refused = refused != NULL, .reductions = reductions, .asked = asked, .secret = secret};
	snprintf(hello.who, sizeof hello.who, "%s", who);
	snprintf(hello.why, sizeof hello.why, "%s", refused ? refused : "");
	char *new_from = ARENA + part * PART + UP(used_before[part]), *new_to = ARENA + part * PART + ((used[part] + 7) & ~7ul);
	size_t frames = (stack_top - frame) & ~7ul;
	// Of what it allocated, the pages that are not blank: the original has never used these, so they are blank there
#define NEW(run) \
	for (char *p = new_from; p < new_to;) { \
		char *q = p; \
		while (q < new_to && !blank(q)) q += PAGE; \
		if (q > new_to) q = new_to; \
		if (q > p) run; \
		p = q > p ? q : p + PAGE; \
	}
#define EACH(run) for (int i = 0; i < tracking; i++) for (char *p = tracked[i].from; p < tracked[i].to;) { char *q = p; while (q < tracked[i].to && written[i][(q - tracked[i].from) / PAGE]) q += PAGE; if (q > p) run; p = q > p ? q : p + PAGE; }
	if (!refused) give_back(); // what it allocated and freed is blank then, and not sent
	off_t said = 0;
	char *text = NULL;
	if (!refused) {
		hello.used = (used[part] + 7) & ~7ul;
		hello.gone = gone_n < GONE ? gone_n : GONE;
		hello.late = reduction && late < hello.gone ? late : hello.gone;
		hello.worked = now() - began - waited;
		EACH((hello.chunks++, hello.bytes += q - p))
		NEW((hello.chunks++, hello.bytes += q - p))
		hello.chunks += 1 + (reduction != NULL);
		hello.bytes += frames + reduction_size;
		said = sys(SYS_lseek, said_err, 0, SEEK_END, 0, 0, 0);
		if (said > 0 && (long)(text = (char *)sys(SYS_mmap, 0, said, PROT_READ, MAP_SHARED, said_err, 0)) > 0) hello.said = said;
	}
	for (int s;; hang_up(s), usleep(20000)) {
		while ((s = dial(&original, 20000)) < 0) {
			if (local && sys(SYS_getppid, 0, 0, 0, 0, 0, 0) == 1) sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
			usleep(3000);
		}
		char heard;
		int ok = all(s, &hello, sizeof hello, 1) && all(s, values, sizeof values, 1);
		if (!refused) {
			EACH(ok = ok && put(s, p, q - p))
			NEW(ok = ok && put(s, p, q - p))
			ok = ok && put(s, frame, frames);
			Chunk c = {reduction_at, reduction_size};
			if (reduction) ok = ok && all(s, &c, sizeof c, 1) && all(s, reduction, reduction_size, 1);
			if (hello.gone) ok = ok && all(s, gone, hello.gone * sizeof *gone, 1);
			if (hello.said) ok = ok && all(s, text, hello.said, 1);
		}
		if (ok && all(s, &heard, 1, 0)) break;
	}
	if (local) sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
	for (;;) usleep(1000000);
}
