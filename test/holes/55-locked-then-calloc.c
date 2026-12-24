// Correct: 0 99  (Tributary: 7311360 99, without a fork)
// Freed memory gave its pages back, and calloc took them for blank. The kernel does not take back what is locked.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
int main(void){ size_t n=1<<20; char *volatile p=malloc(n); if(mlock(p,n)) perror("mlock"); memset(p,7,n); free(p);
 unsigned char *volatile q=calloc(n,1); long s=0; for(size_t i=0;i<n;i++) s+=q[i]; static double a[100];
#pragma omp parallel for
 for(int i=0;i<100;i++) a[i]=i;
 printf("%ld %.0f\n",s,a[99]); }
