// The program's arguments lie above everything else on the stack.
#include <ctype.h>
#include <stdio.h>
#include <string.h>
int main(int c, char **v) {
	int n = strlen(v[0]);
#pragma omp parallel for
	for (int i = 0; i < n; i++) v[0][i] = toupper(v[0][i]);
	puts(strrchr(v[0], '/'));
}
