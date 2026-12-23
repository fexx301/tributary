// every thread adds the same amount: all copies end with the same bytes, and a value-equality rule loses updates
#include <stdio.h>
int main(){ static long n;
#pragma omp parallel for schedule(static)
 for(int i=0;i<80000;i++){
#pragma omp atomic
 n++;}
 printf("n %ld (want 80000)\n",n);}
