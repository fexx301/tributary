// A program that forks the machine it runs in, from inside a function call. Each copy does a share of the work and sends
// it straight to the original, whose address it still has in memory; the original puts the shares together and checks.
#include <poll.h>
#include <stdlib.h>
#include "machine.h"

enum { WORDS = 2 << 20, MOST = 16, PORT = 7000 }; // 16 MiB of work

typedef struct { uint32_t round, number, pid, words; uint64_t secret; char who[104]; } Hello;

static struct sockaddr_in original; // where the original listens

static uint64_t mix(uint64_t x) { // splitmix64: what word x of the work should be
	x += 0x9e3779b97f4a7c15; x = (x ^ x >> 30) * 0xbf58476d1ce4e5b9; x = (x ^ x >> 27) * 0x94d049bb133111eb;
	return x ^ x >> 31;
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

	char ready[16]; // as tributary.so does, it says at its start that it will fork, so that the machine's memory is saved once already
	do { until("/soon", ready, sizeof ready); usleep(20000); } while (strcmp(ready, "yes"));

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
