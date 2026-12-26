/* What the program is made of, and what in it the library cannot follow. */

static int look(struct dl_phdr_info *info, size_t size, void *unused) { // each object that is loaded, the program first
	static const char *const those[] = {
		"libc.so", "ld-linux", "libomp.so", "tributary.so", "libgcc_s.so", "libpthread.so", "libdl.so", "linux-vdso.so"};
	const char *name = strrchr(info->dlpi_name, '/');
	name = name ? name + 1 : info->dlpi_name;
	int is_runtime = 0, is_cxx = !strncmp(name, "libstdc++", 9);
	loaded = info->dlpi_adds;
	if (*info->dlpi_name)
		for (size_t i = 0; i < sizeof those / sizeof *those; i++) is_runtime |= !strncmp(name, those[i], strlen(those[i]));
	is_runtime |= !strcmp(name, "loader"); // ld-linux by the name our images give it
	if (!is_runtime && !is_cxx) find_atomics(info, !strncmp(name, "libatomic.so", 12)); // libstdc++ has them to count references
	uintptr_t fixed = 0;
	for (int i = 0; i < info->dlpi_phnum; i++)
		if (info->dlpi_phdr[i].p_type == PT_GNU_RELRO)
			fixed = info->dlpi_addr + info->dlpi_phdr[i].p_vaddr + info->dlpi_phdr[i].p_memsz;
	for (int i = 0; i < info->dlpi_phnum; i++) {
		const ElfW(Phdr) *p = &info->dlpi_phdr[i];
		uintptr_t from = info->dlpi_addr + p->p_vaddr, to = from + p->p_memsz;
		if (p->p_type == PT_TLS && p->p_memsz && !is_runtime && !is_cxx) off = "it has thread-local variables";
		if (p->p_type != PT_LOAD) continue;
		if (is_runtime) {
			if (!(p->p_flags & PF_X)) continue;
			if (!strncmp(name, "libc.so", 7)) libc = (Range){(char *)from, (char *)to};
			if ((char *)look >= (char *)from && (char *)look < (char *)to) self = (Range){(char *)from, (char *)to};
			if (runtimes == RUNTIMES)
				off = "it is run by more than the library knows";
			else
				runtime[runtimes++] = (Range){(char *)from, (char *)to};
			continue;
		}
		if (is_cxx && (p->p_flags & PF_X)) cxx = (Range){(char *)from, (char *)to};
		if (!(p->p_flags & PF_W)) continue;
		if (from < fixed && fixed <= to) from = fixed; // read-only once it is linked
		from &= ~(uintptr_t)(PAGE - 1); to = UP(to);
		if (from >= to) continue;
		if (images == IMAGES)
			off = "it has more libraries than it follows";
		else
			image[images++] = (Range){(char *)from, (char *)to};
	}
	return 0;
}
static int count_loaded(struct dl_phdr_info *info, size_t size, void *to) {
	*(unsigned long long *)to = info->dlpi_adds;
	return 1;
}

// virtax ends a command of `vx machine exec`, with all of its process group, once whoever asked for it has gone. In a copy nobody
// is there from the start, and virtax learns of that when the command writes something, or, on 0.1.21, within 30 s. So the program
// is out of the group whenever its machine is copied: see out_of_the_group(). But the process that virtax started leads the group,
// and cannot leave it. So from the start the program goes on in a child of that one, which waits for it, hands on what signals it
// gets alone, and ends as it does. Not later: libomp cannot begin anew in a child on a virtax machine.
static pid_t first; // the process that virtax started, if this one goes on in its place
static void step_aside(void) {
	if (getpid() == 1 || getsid(0) != getpid()) return; // the machine's own command, which nobody ends, or from a shell
	sigset_t all, was; siginfo_t info; int how = 0;
	sigfillset(&all); sigprocmask(SIG_BLOCK, &all, &was);
	pid_t self = getpid(), child = fork();
	if (child <= 0) {
		if (!child) { first = self; prctl(PR_SET_PDEATHSIG, SIGKILL); }
		sigprocmask(SIG_SETMASK, &was, NULL);
		return;
	}
	while (waitpid(child, &how, WNOHANG) != child) {
		int sig = sigwaitinfo(&all, &info), out = 0;
		if (sig <= 0 || sig == SIGCHLD) continue;
		// Out of the group, it is being copied, and this may be the copy. That one never comes back, and stops this process
		while (getpgid(child) != self && out++ < 4000) usleep(1000);
		if (out || (info.si_code == SI_USER && info.si_pid)) kill(child, sig); // else all of the group has it
	}
	if (WIFSIGNALED(how)) { signal(WTERMSIG(how), SIG_DFL); sigprocmask(SIG_UNBLOCK, &all, NULL); raise(WTERMSIG(how)); }
	_exit(WEXITSTATUS(how));
}

// Before the machine is copied, and back in the original. One that a shell began can leave the group itself, and misses what the group
// is sent in between. One that leads a group of its own, from a shell that somebody types into, can only do what be_a_copy() does.
static void out_of_the_group(int out) {
	static pid_t group; // the program may have changed it
	if (getsid(0) <= 1) return; // the machine's own command, or begun by it: nobody ends that
	if (out) group = getpgrp();
	setpgid(0, out ? 0 : group);
	if (!first) return;
	prctl(PR_SET_PDEATHSIG, out ? 0 : SIGKILL);
	if (!out && getppid() != first) raise(SIGKILL); // it was ended in between
}

extern void *__libc_stack_end;

__attribute__((constructor)) static void start(void) {
	const char *n = getenv("TRIBUTARY"), *at = getenv("TRIBUTARY_SERVICE");
	int wanted = n ? atoi(n) : 0, by_cxx = 0;
	started = 1;
	if (wanted < 1 || wanted > MOST) return;
	stats = getenv("TRIBUTARY_STATS") != NULL;
	service = at ? at : "10.64.255.200";
	local = !strcmp(service, "fork");
	if (!local) step_aside();
	if (getenv("TRIBUTARY_WORD") && atoi(getenv("TRIBUTARY_WORD")) == 4) word = 4;
	stack_top = __libc_stack_end;
	FILE *all = fopen("/proc/self/maps", "re"); char line[512]; unsigned long from, to;
	// The program's arguments lie above
	while (all && fgets(line, sizeof line, all))
		if (sscanf(line, "%lx-%lx", &from, &to) == 2 && (char *)from <= stack_top && stack_top < (char *)to) {
			stack_top = (char *)to;
			break;
		}
	if (all) fclose(all);
	dl_iterate_phdr(look, NULL);
	// Constructors of the program's libraries run before this one. libstdc++ allocates once for itself; more is for one of them.
	for (int i = 0; i < earlies; i++)
		if (!within(early[i], runtime, runtimes) && !(within(early[i], &cxx, 1) && !by_cxx++))
			off = "a library of its allocated before this one started";
	if (earlies == EARLY) off = "a library of its allocated before this one started";
	struct stat tasks; // a library can have started a thread as it was loaded, before this one could see it
	if (!stat("/proc/self/task", &tasks) && tasks.st_nlink > 3) off = "it has threads of its own";
	if (sysconf(_SC_PAGESIZE) != PAGE) off = "pages are not of 4 KiB here";
	if ((void *)syscall(SYS_mmap, ARENA, PART * (MOST + 1), PROT_READ | PROT_WRITE,
			MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED_NOREPLACE, -1, 0) != ARENA) {
		fprintf(stderr, "tributary: off: no room for its arena\n");
		return;
	}
	setenv("KMP_FORCE_REDUCTION", "tree", 1); // one thread of a copy then ends up with all of that copy's values
	copies = wanted; // from here on, what the program allocates is in the arena
	char body[16];
	// Has the machine's memory saved once now, so that the first region's point holds only what changed since
	if (!local && !off) ask("/soon", body, sizeof body);
}
