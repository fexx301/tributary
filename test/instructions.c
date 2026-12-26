// Reads the functions of an ELF file as the library does, and prints where the atomics are that it would stop at. With -a, where each instruction begins
#include "../guest/tributary.c"
int main(int n, char **v) {
	int f = open(v[1], O_RDONLY); struct stat is;
	if (f < 0 || fstat(f, &is)) return 1;
	uint8_t *file = mmap(NULL, is.st_size, PROT_READ, MAP_PRIVATE, f, 0); const ElfW(Ehdr) *head = (void *)file; const ElfW(Phdr) *p = (void *)(file + head->e_phoff);
	size_t top = 0; const uint8_t *table = NULL;
	for (int i = 0; i < head->e_phnum; i++) if (p[i].p_type == PT_LOAD && p[i].p_vaddr + p[i].p_memsz > top) top = p[i].p_vaddr + p[i].p_memsz;
	uint8_t *base = mmap(NULL, top + PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
	for (int i = 0; i < head->e_phnum; i++) {
		if (p[i].p_type == PT_LOAD) memcpy(base + p[i].p_vaddr, file + p[i].p_offset, p[i].p_filesz);
		if (p[i].p_type == PT_GNU_EH_FRAME) table = base + p[i].p_vaddr;
	}
	const struct dl_phdr_info info = {.dlpi_addr = (uintptr_t)base, .dlpi_phdr = p, .dlpi_phnum = head->e_phnum};
	if (n == 2) {
		find_atomics(&info, 0);
		if (off) { fprintf(stderr, "%s: %s\n", v[1], off); return 1; }
		for (size_t i = 0; i < atomics; i++) printf("%lx\n", (long)(atomic[i].at - base));
		return 0;
	}
	uint32_t functions; memcpy(&functions, table + 8, 4);
	for (uint32_t k = 0; k < functions; k++) {
		int32_t row[2], is_atomic; uint32_t size; size_t len;
		memcpy(row, table + 12 + 8ul * k, 8); memcpy(&size, table + row[1] + 12, 4);
		for (const uint8_t *from = table + row[0], *at = from; at < from + size && (len = instruction(at, &is_atomic, NULL)); at += len)
			if (at == from || at[-1] != 0x9b) printf("%lx\n", (long)(at - base)); // fwait and what comes after it are one to objdump
	}
}
