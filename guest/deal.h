/* A loop with a dynamic or a guided schedule is dealt out by the original, piece by piece, so that a copy which is quicker or
   began sooner does more of it. What a number was given is kept: a copy that takes a lost one's place asks the same questions
   and gets the same answers, so its iterations are the lost one's, and nobody else's. */

extern int omp_get_num_threads(void), omp_get_max_threads(void), omp_get_num_teams(void), omp_get_max_active_levels(void);
extern void __kmpc_for_static_fini(void *, int32_t);
enum { DEALT = 64 }; // loops of this kind in one region
typedef struct { uint32_t loop, nth; uint64_t trip, least, chunk; } Want; // a copy's nth question about a loop
typedef struct { uint64_t first, count, trip; } Deal; // count 0: nothing is left. trip: how long the loop is, as the first copy to ask had it
static struct { uint32_t copy, loop; Deal deal; } *given;
static size_t givens, given_room;
static uint64_t dealt[DEALT], agreed[DEALT];

static void deal(int s, uint32_t copy) { // in the original
	Want w; Deal d = {0};
	if (!all(s, &w, sizeof w, 0) || w.loop >= DEALT) return;
	uint32_t nth = w.nth;
	for (size_t i = 0; i < givens; i++)
		if (given[i].copy == copy && given[i].loop == w.loop && !nth--) {
			all(s, &given[i].deal, sizeof d, 1);
			return;
		}
	if (givens == given_room) {
		void *more = __libc_realloc(given, (given_room * 2 + 256) * sizeof *given);
		if (!more) return; // it asks again
		given = more; given_room = given_room * 2 + 256;
	}
	if (!agreed[w.loop]) agreed[w.loop] = w.trip;
	w.trip = agreed[w.loop]; // two copies that cut a loop differently would leave some of it out
	uint64_t left = w.trip - dealt[w.loop], n = left / (2 * copies); // less and less, so that all end at about the same time
	if (n < w.least) n = w.least;
	uint64_t unit = w.chunk; // the iterations of a chunk are one thread's, in order
	if (w.trip >= 512ul * copies) while (unit & 7) unit *= 2; // as cut() does
	n = (n + unit - 1) / unit * unit;
	d = (Deal){dealt[w.loop], n < left ? n : left, w.trip};
	dealt[w.loop] += d.count;
	given[givens].copy = copy; given[givens].loop = w.loop; given[givens++].deal = d;
	all(s, &d, sizeof d, 1);
}

typedef struct { uint32_t asked; int over; uint64_t at, to, trip; } Pile; // in a copy: what it has of a loop and has not begun
static Pile pile[DEALT];
static pthread_mutex_t pile_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t taken(void) { // changes as threads of this copy take more of its loops
	uint64_t all = 0;
	for (int i = 0; i < DEALT; i++) all += pile[i].asked + __atomic_load_n(&pile[i].at, __ATOMIC_RELAXED);
	return all;
}
static __thread uint32_t loops_met;
// The loop this thread is in, and what it has taken of the pile
static __thread struct { int on, guided; uint32_t loop; uint64_t trip, chunk, at, to, base, step; } turn;

static void tried_loop(uint64_t trip);
static int take_turn(uint64_t *first, uint64_t *last) { // the next chunk for this thread, or 0
	if (turn.at == turn.to) {
		if (trying) { tried_loop(turn.trip); return 0; }
		Pile *p = &pile[turn.loop];
		uint64_t threads = REAL(omp_get_num_threads)();
		pthread_mutex_lock(&pile_lock);
		if (p->at == p->to && !p->over && turn.trip) {
			Hello hello = {.number = number, .pid = getpid(), .secret = secret, .what = WANTS};
			Want w = {turn.loop, p->asked++, turn.trip, turn.chunk > turn.trip / threads ? turn.chunk : turn.chunk * threads,
				turn.chunk < turn.trip ? turn.chunk : turn.trip};
			Deal d;
			double asked = now();
			for (int s, ok = 0; !ok;) {
				if ((s = dial(&original, 2000)) >= 0) {
					ok = all(s, &hello, sizeof hello, 1) && all(s, &w, sizeof w, 1) && all(s, &d, sizeof d, 0);
					hang_up(s);
				} else if (local && sys(SYS_getppid, 0, 0, 0, 0, 0, 0) == 1)
					sys(SYS_exit_group, 0, 0, 0, 0, 0, 0);
				if (!ok) usleep(3000);
			}
			p->at = d.first; p->to = d.first + d.count; p->over = !d.count; p->trip = d.trip;
			waited += now() - asked;
			if (!in_pieces && d.trip != turn.trip) tell("a loop that is not equally long in all copies");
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

static uint64_t pieces_agreed(void) { return pile[turn.loop].trip; }
static void deal_pieces(void) {
	turn.guided = 0; turn.loop = loops_met++; turn.trip = pieces_wanted; turn.chunk = 1; turn.at = turn.to = 0;
}
