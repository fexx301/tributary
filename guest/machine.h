// What a program inside a virtax machine needs to fork that machine: used by fork.c and by tributary.c.
#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

static const char *service; // the host service's address
static char who[104];       // in a copy: its machine and the server it woke on
static struct in_addr moved; // in a copy: where its original is, if it is another than at the point

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }

// System calls made from here and not from libc: tributary.c lets a copy make these alone, by where they come from.
static inline __attribute__((always_inline)) long sys(long n, long a, long b, long c, long d, long e, long f) {
#if defined __x86_64__
	register long r10 __asm__("r10") = d, r8 __asm__("r8") = e, r9 __asm__("r9") = f;
	__asm__ volatile("syscall" : "+a"(n) : "D"(a), "S"(b), "d"(c), "r"(r10), "r"(r8), "r"(r9) : "rcx", "r11", "memory");
	return n;
#elif defined __aarch64__
	register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c, x3 __asm__("x3") = d,
					 x4 __asm__("x4") = e, x5 __asm__("x5") = f;
	__asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5) : "memory");
	return x0;
#endif
}
static void hang_up(int s) { sys(SYS_close, s, 0, 0, 0, 0, 0); }

static int dial(const struct sockaddr_in *to, int ms) {
	int s = sys(SYS_socket, AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0, 0, 0, 0);
	struct timeval limit = {ms / 1000, ms % 1000 * 1000};
	if (s < 0) return -1;
	int one = 1;
	sys(SYS_setsockopt, s, IPPROTO_TCP, TCP_NODELAY, (long)&one, sizeof one, 0);
	sys(SYS_setsockopt, s, SOL_SOCKET, SO_RCVTIMEO, (long)&limit, sizeof limit, 0);
	sys(SYS_setsockopt, s, SOL_SOCKET, SO_SNDTIMEO, (long)&limit, sizeof limit, 0);
	if (!sys(SYS_connect, s, (long)to, sizeof *to, 0, 0, 0)) return s;
	hang_up(s);
	return -1;
}

static int all(int s, void *at, size_t n, int sending) {
	for (char *p = at; n;) {
		long did = sys(sending ? SYS_sendto : SYS_recvfrom, s, (long)p, n, sending ? MSG_NOSIGNAL : 0, 0, 0);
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
		while (
			have < (int)sizeof text - 1 && (n = sys(SYS_recvfrom, s, (long)(text + have), sizeof text - 1 - have, 0, 0, 0)) > 0)
			have += n;
		text[have] = 0;
		char *start = strstr(text, "\r\n\r\n");
		if (n == 0 && start && !strncmp(text + 9, "200", 3)) got = snprintf(body, room, "%s", start + 4);
	}
	hang_up(s);
	return got;
}

// Asks until it is answered, or has not been for ms.
static int until(const char *path, char *body, size_t room, double ms) {
	for (double from = now(); ask(path, body, room) < 0; usleep(3000)) if (now() - from > ms) return 0;
	return 1;
}

static struct sockaddr_in own_address(void) { // the one this machine has now. A copy has another than its original
	struct sockaddr_in own = {0}, to = {.sin_family = AF_INET, .sin_port = htons(80)};
	socklen_t size = sizeof own;
	int s = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	inet_pton(AF_INET, service, &to.sin_addr);
	if (s < 0 || connect(s, (void *)&to, sizeof to) || getsockname(s, (void *)&own, &size)) own.sin_family = 0;
	if (s >= 0) close(s);
	return own;
}

// Returns in every copy with its number, from 0, and in the original with -1; or with -2, in the original alone, when no
// copies can be had: the fork failed, took longer than ms, or the service has not answered for 10 s.
static int machine_fork(int round, int copies, double ms) {
	char path[128], body[160];
	const double called = now();
	const struct sockaddr_in own = own_address();
	int asked = 0; // for one round any number of times makes one fork
	for (double heard = called;; usleep(3000)) {
		int number;
		if (asked) snprintf(path, sizeof path, "/role?round=%d", round);
		else snprintf(path, sizeof path, "/fork?round=%d&copies=%d", round, copies);
		if (ask(path, body, sizeof body) >= 0) {
			heard = now();
			if (!asked) asked = !strcmp(body, "yes");
			else if (!strcmp(body, "original")) return -1;
			else if (!strcmp(body, "failed")) return -2;
			else {
				char at[16] = "";
				if (sscanf(body, "copy %d %103s %15s", &number, who, at) >= 2) { inet_pton(AF_INET, at, &moved); return number; }
			}
		}
		// A copy that gave up would go on as a second original, so only the one that still has its address may.
		if ((now() - heard > 10000 || now() - called > ms) && own.sin_family &&
			own_address().sin_addr.s_addr == own.sin_addr.s_addr)
			return -2;
	}
}
