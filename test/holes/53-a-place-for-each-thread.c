// Correct: 400 hits 56  (Tributary, 2 copies: 116, "merged", and it wrote behind the array)
// A thread takes a place at its first hit, and there are as many as threads. A loop dealt out in pieces is run anew for each, and to
// the program every piece is one thread more. Who knows how many there are gets no pieces.
#include <stdio.h>
#include <stdlib.h>
#include <math.h>
#include <omp.h>
int main(void){ static double a[4096]; int slots=omp_get_max_threads(), next=0;
 long *hits=calloc(slots,sizeof *hits), *after=malloc(8*sizeof *after); for(int i=0;i<8;i++) after[i]=7;
#pragma omp parallel
 { int me=-1;
#pragma omp for schedule(static) nowait
 for(int i=0;i<4096;i++){ double x=i; for(int k=0;k<4000;k++) x=sin(x)+i; a[i]=x;
  if(i>=1100&&i<1500){ if(me<0){
#pragma omp atomic capture
   me=next++; }
   hits[me]++; } }
 }
 long s=0,t=0; for(int i=0;i<slots;i++) s+=hits[i]; for(int i=0;i<8;i++) t+=after[i];
 printf("%ld hits %ld\n",s,t); }
