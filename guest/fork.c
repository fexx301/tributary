// A program that forks the machine it runs in, from inside a function call. Each copy does a share of the work and sends
// it straight to the original, whose address it still has in memory; the original puts the shares together and checks.
#include <arpa/inet.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

enum { WORDS = 2 << 20, MOST = 16, PORT = 7000 }; // 16 MiB of work

typedef struct { uint32_t round, number, pid, words; uint64_t secret; char who[104]; } Hello;

static const char *service;
static struct sockaddr_in original; // where the original listens
static char who[104];               // in a copy: its machine and the server it woke on

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }

static uint64_t mix(uint64_t x) { // splitmix64: what word x of the work should be
	x += 0x9e3779b97f4a7c15; x = (x ^ x >> 30) * 0xbf58476d1ce4e5b9; x = (x ^ x >> 27) * 0x94d049bb133111eb;
	return x ^ x >> 31;
}

static int dial(const struct sockaddr_in *to, int ms) {
	int s = socket(AF_INET, SOCK_STREAM, 0);
	struct timeval limit = {ms / 1000, ms % 1000 * 1000};
	setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
	setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof limit);
	if (!connect(s, (const struct sockaddr *)to, sizeof *to)) return s;
	close(s);
	return -1;
}

static int all(int s, void *at, size_t n, int sending) {
	for (char *p = at; n;) {
		ssize_t did = sending ? send(s, p, n, MSG_NOSIGNAL) : recv(s, p, n, 0);
		if (did <= 0) return 0;
		p += did; n -= did;
	}
	return 1;
}

// One short request to the host service. A copy wakes with a new address, so a connection of the original's is dead in
// it: every wait is bounded, and the caller asks again. Answers the length of the body, or -1.
static int ask(const char *path, char *body, size_t room) {
	struct sockaddr_in to = {.sin_family = AF_INET, .sin_port = htons(80)};
	inet_pton(AF_INET, service, &to.sin_addr);
	static char text[4096];
	int got = -1, have = 0, n = snprintf(text, sizeof text, "GET %s HTTP/1.0\r\n\r\n", path), s = dial(&to, 100);
	if (s < 0) return -1;
	if (all(s, text, n, 1)) {
		while (have < (int)sizeof text - 1 && (n = recv(s, text + have, sizeof text - 1 - have, 0)) > 0) have += n;
		text[have] = 0;
		char *start = strstr(text, "\r\n\r\n");
		if (n == 0 && start && !strncmp(text + 9, "200", 3)) got = snprintf(body, room, "%s", start + 4);
	}
	close(s);
	return got;
}

static void until(const char *path, char *body, size_t room) { while (ask(path, body, room) < 0) usleep(3000); }

// Returns in every copy with its number, from 0, and in the original with -1.
static int machine_fork(int round, int copies) {
	char path[128], body[160];
	snprintf(path, sizeof path, "/fork?round=%d&copies=%d", round, copies);
	until(path, body, sizeof body); // asking twice for one round makes one fork
	snprintf(path, sizeof path, "/role?round=%d", round);
	for (;; usleep(3000)) {
		int number;
		if (ask(path, body, sizeof body) < 0) continue;
		if (!strcmp(body, "original")) return -1;
		if (sscanf(body, "copy %d %103s", &number, who) == 2) return number;
	}
}

static void share(int number, int copies, size_t *from, size_t *words) {
	*from = (size_t)WORDS * number / copies;
	*words = (size_t)WORDS * (number + 1) / copies - *from;
}

int main(int argc, char **argv) {
	if (argc != 4) return 2;
	service = argv[1];
	int rounds = atoi(argv[2]), copies = atoi(argv[3]), one = 1;
	if (copies < 1 || copies > MOST) return 2;
	setvbuf(stdout, NULL, _IONBF, 0);
	FILE *random = fopen("/dev/urandom", "rb");
	uint64_t *secret = malloc(sizeof *secret), *work = malloc(WORDS * sizeof *work);
	if (!random || !secret || !work) return 1;

	struct sockaddr_in out = {.sin_family = AF_INET, .sin_port = htons(80)};
	socklen_t size = sizeof original;
	inet_pton(AF_INET, service, &out.sin_addr);
	int probe = socket(AF_INET, SOCK_DGRAM, 0), door = socket(AF_INET, SOCK_STREAM, 0);
	if (connect(probe, (void *)&out, sizeof out) || getsockname(probe, (void *)&original, &size)) return 1;
	original.sin_port = htons(PORT);
	setsockopt(door, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
	struct sockaddr_in any = {.sin_family = AF_INET, .sin_port = htons(PORT)};
	if (bind(door, (void *)&any, sizeof any) || listen(door, MOST)) return 1;

	for (int round = 0; round < rounds; round++) {
		static char path[4000];
		char body[160];
		size_t from, words;
		if (fread(secret, sizeof *secret, 1, random) != 1) return 1;
		memset(work, 0, WORDS * sizeof *work);
		double called = now();
		int number = machine_fork(round, copies);

		if (number >= 0) { // a copy: say hello, do the share, send it
			share(number, copies, &from, &words);
			Hello hello = {round, number, getpid(), words, *secret, ""};
			memcpy(hello.who, who, sizeof who);
			close(door);
			for (int s;; close(s), usleep(20000)) {
				while ((s = dial(&original, 1000)) < 0) usleep(3000);
				if (!all(s, &hello, sizeof hello, 1)) continue;
				for (size_t i = from; i < from + words; i++) work[i] = mix(*secret + i);
				char heard;
				if (all(s, work + from, words * sizeof *work, 1) && all(s, &heard, 1, 0)) break;
			}
			for (;;) pause(); // its part is done
		}

		double returned = now() - called, back = 0;
		int here = 0, n = snprintf(path, sizeof path, "/done?round=%d&secret=%016llx&pid=%d&returned=%.0f&copies=", round,
					   (unsigned long long)*secret, getpid(), returned);
		char had[MOST] = {0};
		for (double limit = now() + 30000; here < copies && now() < limit;) {
			struct pollfd wait = {door, POLLIN, 0};
			if (poll(&wait, 1, 100) != 1) continue;
			int s = accept(door, NULL, NULL);
			struct timeval most = {5, 0};
			setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &most, sizeof most);
			Hello hello;
			if (all(s, &hello, sizeof hello, 0) && (int)hello.round == round && hello.number < (uint32_t)copies && !had[hello.number]) {
				double heard = now() - called;
				share(hello.number, copies, &from, &words);
				if (hello.words == words && all(s, work + from, words * sizeof *work, 0) && all(s, "k", 1, 1)) {
					had[hello.number] = 1, here++;
					if (heard > back) back = heard;
					hello.who[sizeof hello.who - 1] = 0;
					n += snprintf(path + n, sizeof path - n, "%d_%s_%016llx_%d_%.0f_%.0f,", hello.number, hello.who,
						      (unsigned long long)hello.secret, hello.pid, heard, now() - called);
				}
			}
			close(s);
		}
		double merged = now() - called;
		size_t wrong = 0;
		for (size_t i = 0; i < WORDS; i++) wrong += work[i] != mix(*secret + i);
		snprintf(path + n, sizeof path - n, "&back=%.0f&merged=%.0f&wrong=%zu", back, merged, wrong);
		until(path, body, sizeof body);
		snprintf(path, sizeof path, "/cleared?round=%d", round);
		do { until(path, body, sizeof body); usleep(3000); } while (strcmp(body, "yes"));
	}
	puts("the original made every call and is still here");
	for (;;) pause();
}
