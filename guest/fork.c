// A program that forks the machine it runs in, from inside a function call, and says what each copy still knows.
#include <arpa/inet.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

static const char *service;

// One short request. A copy wakes with a new address, so a connection of the original's is dead in it: every wait is
// bounded, and the caller asks again. Answers the length of the body, or -1.
static int ask(const char *path, char *body, size_t room) {
	int s = socket(AF_INET, SOCK_STREAM, 0);
	if (s < 0) return -1;
	struct timeval limit = {0, 100000};
	setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
	setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof limit);
	struct sockaddr_in to = {.sin_family = AF_INET, .sin_port = htons(80)};
	inet_pton(AF_INET, service, &to.sin_addr);
	char text[1024];
	int got = -1, have = 0, n = snprintf(text, sizeof text, "GET %s HTTP/1.0\r\n\r\n", path);
	if (!connect(s, (struct sockaddr *)&to, sizeof to) && send(s, text, n, MSG_NOSIGNAL) == n) {
		while (have < (int)sizeof text - 1 && (n = recv(s, text + have, sizeof text - 1 - have, 0)) > 0) have += n;
		text[have] = 0;
		char *start = strstr(text, "\r\n\r\n");
		if (n == 0 && start && !strncmp(text + 9, "200", 3)) got = snprintf(body, room, "%s", start + 4);
	}
	close(s);
	return got;
}

static void until(const char *path, char *body, size_t room) {
	while (ask(path, body, room) < 0) usleep(3000);
}

// Returns in every copy with its number, from 0, and in the original with -1.
static int machine_fork(int round, int copies) {
	char path[128], body[64];
	snprintf(path, sizeof path, "/fork?round=%d&copies=%d", round, copies);
	until(path, body, sizeof body); // asking twice for one round makes one fork
	snprintf(path, sizeof path, "/role?round=%d", round);
	for (;; usleep(3000)) {
		int number;
		if (ask(path, body, sizeof body) < 0) continue;
		if (!strcmp(body, "original")) return -1;
		if (sscanf(body, "copy %d", &number) == 1) return number;
	}
}

int main(int argc, char **argv) {
	if (argc != 4) return 2;
	service = argv[1];
	int rounds = atoi(argv[2]), copies = atoi(argv[3]);
	setvbuf(stdout, NULL, _IONBF, 0);
	FILE *random = fopen("/dev/urandom", "rb");
	uint64_t *secret = malloc(sizeof *secret);
	if (!random || !secret) return 1;
	for (int round = 0; round < rounds; round++) {
		char path[256], body[64];
		if (fread(secret, sizeof *secret, 1, random) != 1) return 1;
		int number = machine_fork(round, copies);
		snprintf(path, sizeof path, "/report?round=%d&number=%d&secret=%016llx&pid=%d", round, number,
			 (unsigned long long)*secret, getpid());
		until(path, body, sizeof body);
		if (number >= 0) for (;;) pause(); // a copy has done its part
		snprintf(path, sizeof path, "/cleared?round=%d", round);
		do { until(path, body, sizeof body); usleep(3000); } while (strcmp(body, "yes"));
	}
	puts("the original made every call and is still here");
	for (;;) pause();
}
