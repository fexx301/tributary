// an atomic maximum: copies change different bytes of one number, so a byte-level rule mixes them
#include <stdio.h>
#include <omp.h>
int main(){ static long m; long v[2]={0x01,0x0200};
#pragma omp parallel for schedule(static,1)
 for(int i=0;i<2;i++){ if(v[i]>m){
#pragma omp atomic write
 m=v[i];} }
 printf("max %ld (want 512)\n",m);}
