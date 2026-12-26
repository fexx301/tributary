/* The atomics and fences of the program's own code. By one an iteration can go by what others did: under a lock of the program's own
   making, say. A copy sees nothing of what other copies do, and the merge would not find it out: each sees that a place is free,
   and takes another. So in a copy there is a breakpoint on each of them, and a region that comes to one stays here.

   That takes the place of every instruction, since a breakpoint in the middle of one would make another of it. So the functions
   are read from their beginnings, which the table that compilers leave for exceptions tells. Assembly may have a table of numbers among its
   instructions, and a breakpoint must not change one of these. So a function with something that no program has an instruction for gets
   one at its beginning instead: then nobody may call it. */

static struct { uint8_t *at, was; } *atomic; static size_t atomics, atomic_room; // where they are, and the first byte of each
static Range code[IMAGES]; static int codes; // and the memory they are in

#if defined __x86_64__
static const uint8_t stop[] = {0xcc}; // int3
static int lockable(int map, int op, int kind) {
	if (map == 1) switch (op) {
	case 0xab: case 0xb0: case 0xb1: case 0xb3: case 0xbb: case 0xc0: case 0xc1: return 1; // bts, cmpxchg, btr, btc, xadd
	case 0xba: return kind > 4;
	case 0xc7: return kind == 1; // cmpxchg of 8 or 16 bytes
	} else if (map == 0) switch (op) {
	case 0x80: case 0x81: case 0x83: return kind < 7;
	case 0x86: case 0x87: return 1;
	case 0xf6: case 0xf7: return kind == 2 || kind == 3; // not, neg
	case 0xfe: case 0xff: return kind < 2;                // inc, dec
	default: return op < 0x38 && (op & 7) < 2;            // add, or, adc, sbb, and, sub, xor
	}
	return 0;
}
// How long this instruction is, or 0 if it is none that a program has: those for the kernel are left out. Whether it is an atomic, a fence,
// or what one waits for another with. Where its operand is told
static size_t instruction(const uint8_t *at, int *is_atomic, const uint8_t **operand) {
	const uint8_t *p = at; int locked = 0, small = 0, wide = 0, map = 0, newer = 0, has_operand = 1, constant = 0;
	for (;; p++)
		if (*p == 0xf0) locked = 1;
		else if (*p == 0x66) small = 1;
		else if (!memchr("\x67\xf2\xf3\x2e\x36\x3e\x26\x64\x65", *p, 9)) break;
	if ((*p & 0xf0) == 0x40) wide = *p++ & 8;
	int op = *p++;
	if (op == 0x0f) { map = 1; op = *p++; if (op == 0x38 || op == 0x3a) map = op == 0x38 ? 2 : 3, op = *p++; }
	else if (op == 0xc5) newer = map = 1, op = p[1], p += 2; // VEX, XOP and EVEX: those for AVX and the like
	else if (op == 0xc4 || (op == 0x8f && *p & 8)) newer = 1, map = *p & 31, op = p[2], p += 3;
	else if (op == 0x62) newer = 1, map = *p & 7, op = p[3], p += 4;
	const int number = small && !wide ? 2 : 4;
	if (map == 0 && newer) return 0;
	if (map == 0) switch (op) {
	case 0x00 ... 0x3f:
		if ((op & 7) > 5) return 0;
		has_operand = (op & 7) < 4; constant = (op & 7) == 4 ? 1 : (op & 7) == 5 ? number : 0;
		break;
	case 0x50 ... 0x5f: case 0x90 ... 0x99: case 0x9b ... 0x9f: case 0xa4 ... 0xa7: case 0xaa ... 0xaf: case 0xc3: case 0xc9: case 0xcc:
	case 0xf5: case 0xf8: case 0xf9: case 0xfc: case 0xfd: has_operand = 0; break;
	case 0x6a: case 0x70 ... 0x7f: case 0xa8: case 0xb0 ... 0xb7: case 0xe0 ... 0xe3: case 0xeb: has_operand = 0; constant = 1; break;
	case 0xc2: has_operand = 0; constant = 2; break;
	case 0x68: case 0xa9: has_operand = 0; constant = number; break;
	case 0xe8: case 0xe9: has_operand = 0; constant = 4; break;
	case 0xb8 ... 0xbf: has_operand = 0; constant = wide ? 8 : number; break;
	case 0xa0 ... 0xa3: has_operand = 0; constant = memchr(at, 0x67, p - at) ? 4 : 8; break;
	case 0x6b: case 0x80: case 0x83: case 0xc0: case 0xc1: case 0xc6: constant = 1; break;
	case 0x69: case 0x81: case 0xc7: constant = number; break;
	case 0xf6: case 0xf7: constant = (*p & 0x38) > 8 ? 0 : op == 0xf6 ? 1 : number; break;
	case 0x8f: if (*p & 0x38) return 0; break;
	case 0x63: case 0x84 ... 0x8e: case 0xd0 ... 0xd3: case 0xd8 ... 0xdf: case 0xfe: case 0xff: break;
	default: return 0;
	} else if (map == 1) switch (op) {
	case 0x05: case 0x0b: case 0x31: case 0xa0 ... 0xa2: case 0xa8 ... 0xaa: case 0xc8 ... 0xcf: has_operand = newer; break;
	case 0x77: has_operand = 0; break;
	case 0x80 ... 0x8f: has_operand = newer; constant = newer ? 0 : 4; break;
	case 0x0f: case 0x70 ... 0x73: case 0xa4: case 0xac: case 0xba: case 0xc2: case 0xc4 ... 0xc6: constant = 1; break;
	case 0x04: case 0x06 ... 0x0a: case 0x0c: case 0x0e: case 0x20 ... 0x27: case 0x30: case 0x32 ... 0x37: case 0x39: case 0x3b ... 0x3f:
	case 0x78 ... 0x7b: if (!newer) return 0;
	} else if (map == 3 || map == 8) constant = 1;
	else if (map == 10) constant = 4;
	else if (map != 2 && map != 5 && map != 6 && map != 9) return 0;
	if (operand) *operand = has_operand ? p : NULL;
	if (locked && (!has_operand || *p >= 0xc0 || newer || !lockable(map, op, *p >> 3 & 7))) return 0;
	// xchg with memory is one without saying so, mfence is the fence, and pause stands in loops that wait
	*is_atomic = locked || (map == 0 && op == 0x90 && *at == 0xf3) || (map == 0 && (op & 0xfe) == 0x86 && *p < 0xc0) || (map == 1 && !newer && op == 0xae && (*p & 0xf8) == 0xf0);
	if (has_operand) {
		int way = *p >> 6, base = *p++ & 7;
		if (way < 3 && base == 4) base = *p++ & 7;
		if (way < 3) p += way == 1 ? 1 : way == 2 || base == 5 ? 4 : 0;
	}
	return p + constant - at;
}
#else
static const uint8_t stop[] = {0, 0, 0x20, 0xd4}; // brk #0
static size_t instruction(const uint8_t *at, int *is_atomic, const uint8_t **operand) {
	uint32_t i; memcpy(&i, at, sizeof i);
	const int reads = i >> 22 & 1, swaps = i >> 21 & 1 && (i >> 23 & 1 || !(i >> 31)); // cas and casp, which may also say that they read
	*is_atomic = ((i & 0x3f000000) == 0x08000000 && (swaps || !reads)) // stxr, stlr, cas
		|| ((i & 0x3b200c00) == 0x38200000 && (i >> 12 & 15) != 12)    // ldadd and its like, and swp; not ldapr
		|| (i & 0xfffff3ff) == 0xd50333bf                              // dmb, for loads and stores
		|| i == 0xd503203f || i == 0xd503205f;                         // yield and wfe, which stand in loops that wait
	if (operand) *operand = NULL;
	return 4;
}
#endif

static void stop_there(const uint8_t *at) {
	if (atomics == atomic_room) {
		void *more = __libc_realloc(atomic, (atomic_room * 2 + 256) * sizeof *atomic);
		if (!more) { off = "no memory to note its atomics in"; return; }
		atomic = more; atomic_room = atomic_room * 2 + 256;
	}
	atomic[atomics].at = (uint8_t *)at; atomic[atomics++].was = *at;
}
static long noted(const uint8_t *at) {
	for (size_t i = 0; i < atomics; i++) if (atomic[i].at == at) return i;
	return -1;
}

static void find_atomics(const struct dl_phdr_info *info, int whole) { // in one object that is loaded. whole: nothing in it may run in a copy
	const uint8_t *table = NULL; const size_t others = atomics; const int first = codes;
	for (int i = 0; i < info->dlpi_phnum; i++) {
		const ElfW(Phdr) *p = &info->dlpi_phdr[i]; const uintptr_t from = info->dlpi_addr + p->p_vaddr;
		if (p->p_type == PT_GNU_EH_FRAME) table = (uint8_t *)from;
		if (p->p_type != PT_LOAD || !(p->p_flags & PF_X)) continue;
		if (codes == IMAGES) { off = "it has more libraries than it follows"; return; }
		code[codes++] = (Range){(char *)(from & ~(uintptr_t)(PAGE - 1)), (char *)UP(from + p->p_memsz)};
	}
	if (codes == first) return;
	// Its numbers have 4 bytes, and count from where they stand or from the table: so all linkers write it
	if (!table || memcmp(table, "\1\x1b\3\x3b", 4)) { off = "it has code without a table of its functions"; return; }
	uint32_t functions; memcpy(&functions, table + 8, 4);
	for (uint32_t f = 0; f < functions; f++) {
		int32_t row[2], start; uint32_t size;
		memcpy(row, table + 12 + 8ul * f, 8);
		const uint8_t *from = table + row[0], *told = table + row[1];
		memcpy(&start, told + 8, 4); memcpy(&size, told + 12, 4);
		if (told + 8 + start != from) { off = "it has a table of its functions that is of another kind"; return; }
		if (whole) { stop_there(from); continue; }
#if defined __x86_64__
		// None has one without these
		if (!memchr(from, 0xf0, size) && !memchr(from, 0x86, size) && !memchr(from, 0x87, size) && !memmem(from, size, "\xf3\x90", 2)) continue;
#endif
		const size_t before = atomics; size_t n; int is_atomic;
		for (const uint8_t *at = from; at < from + size; at += n) {
			if (!(n = instruction(at, &is_atomic, NULL))) { atomics = before; stop_there(from); break; } // then nobody may call it
			if (is_atomic) stop_there(at);
		}
	}
	if (atomics == others) codes = first;
}

#if defined __x86_64__
// How many own what a shared pointer of C++ points to: a copy may change that. All that an iteration learns by it is whether it was the
// last of them, and if two copies leave other numbers, the merge finds that. The number lies 8 or 12 bytes into an object whose type
// has a name to know it by
static int counts_owners(const uint8_t *at, const greg_t *r) {
	static const int registers[] = {REG_RAX, REG_RCX, REG_RDX, REG_RBX, REG_RSP, REG_RBP, REG_RSI, REG_RDI, REG_R8, REG_R9, REG_R10, REG_R11,
		REG_R12, REG_R13, REG_R14, REG_R15};
	const uint8_t *operand; int is_atomic, prefix = (at[1] & 0xf0) == 0x40 ? at[1] : 0;
	if (*at != 0xf0 || prefix & 10 || !instruction(at, &is_atomic, &operand) || !operand || *operand >> 6 != 1) return 0;
	const int base = (*operand & 7) + 8 * (prefix & 1);
	if ((base & 7) == 4 && *++operand != 0x24) return 0;
	if (operand[1] != 8 && operand[1] != 12) return 0;
	const char *const *const *object = (void *)r[registers[base]], *const *type = (void *)(*object)[-1]; // if it is none, this may fault: then the region stays here
	return type && strstr(type[1], "_Sp_counted_");
}
#endif

static const char by_others[] = "an atomic or a wait, by which an iteration can go by others";
static void stopped(int sig, siginfo_t *info, void *context) {
#if defined __x86_64__
	greg_t *r = ((ucontext_t *)context)->uc_mcontext.gregs; uint8_t *at = (uint8_t *)r[REG_RIP] - 1, whole[16];
	const long i = noted(at);
	memcpy(whole, at, sizeof whole);
	if (i >= 0 && (whole[0] = atomic[i].was, counts_owners(whole, r))) { *at = whole[0]; r[REG_RIP]--; return; } // at this place it does nothing else
#endif
	tell(by_others);
}

static void stop_at_atomics(void) { // in a copy, or in a trial
	const struct sigaction act = {.sa_sigaction = stopped, .sa_flags = SA_SIGINFO | SA_NODEFER};
	sigaction(SIGTRAP, &act, NULL);
	for (int i = 0; i < codes; i++)
		if (syscall(SYS_mprotect, code[i].from, code[i].to - code[i].from, PROT_READ | PROT_WRITE | PROT_EXEC)) tell("no way to stop at its atomics");
	for (size_t i = 0; i < atomics; i++) {
		memcpy(atomic[i].at, stop, sizeof stop);
		__builtin___clear_cache((char *)atomic[i].at, (char *)atomic[i].at + sizeof stop);
	}
}
