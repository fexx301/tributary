/* In the original: the merge. */

static size_t size_of(const Hello *h) { return h->bytes + h->chunks * sizeof(Chunk) + h->said; } // what it said comes last

static void *hear(void *of) { // one copy's answer, each on a thread of its own
	Copy *c = of;
	int state = BROKE_OFF;
	if (!all(c->socket, c->values, sizeof c->values, 0)) goto end;
	c->data = (char *)syscall(
		SYS_mmap, NULL, size_of(&c->hello) + PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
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

// One page that several copies sent: whether they agree, and then what they make of it
static const char *settle(Piece *first, int write) {
	static char said[80];
	uint8_t owner[HALVES] = {0}; uint32_t value[HALVES];
	for (Piece *p = first; p; p = p->next) if (p->page == first->page) for (int w = 0; w < p->halves; w++) {
		int half = p->first + w; uint32_t new; memcpy(&new, p->from + 4 * w, 4);
		if (new == first->page[half]) continue;
		int other = owner[half] ? owner[half] : word == 8 ? owner[half ^ 1] : 0;
		if (other && other != p->copy + 1) {
			snprintf(said, sizeof said, "copies %d and %d both changed the word at %p", other - 1, p->copy,
				(void *)(first->page + half));
			return said;
		}
		owner[half] = p->copy + 1; value[half] = new;
	}
	if (write) for (int w = 0; w < HALVES; w++) if (owner[w]) first->page[w] = value[w];
	return NULL;
}

typedef struct { Piece *from, *to; pthread_t thread; } Batch;
// The first write to each page after a point costs the machine a fault, so several processors share them
static void *lay(void *of) {
	Batch *b = of;
	for (Piece *p = b->from; p < b->to; p++)
		if (p->shared == 2)
			settle(p, 1);
		else if (!p->shared)
			memcpy(p->page + p->first, p->from, 4 * p->halves);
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
	for (int i = 0; i < copies; i++)
		*sent += all_of[i].hello.bytes, most += all_of[i].hello.bytes / PAGE + 2 * all_of[i].hello.chunks + 2;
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
	// The last sent comes first in its bucket, and has all others of its page after it
	for (size_t i = n; i-- > 0 && !why;) if (piece[i].shared) {
		int seen = 0;
		for (Piece *q = bucket[((uintptr_t)piece[i].page / PAGE * 0x9e3779b97f4a7c15) >> 50]; q != &piece[i]; q = q->next)
			seen |= q->page == piece[i].page;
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
