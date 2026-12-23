#include <stdio.h>
#include <stdlib.h>
#include <math.h>
#define N 1500
int main(){ double(*p)[3]=malloc(N*24),(*v)[3]=calloc(N,24),(*f)[3]=malloc(N*24);srand(7);
 for(int i=0;i<N;i++)for(int k=0;k<3;k++)p[i][k]=rand()/(double)RAND_MAX;
 for(int s=0;s<10;s++){
#pragma omp parallel for
 for(int i=0;i<N;i++){double a[3]={0};for(int j=0;j<N;j++){double d[3],r=1e-3;for(int k=0;k<3;k++){d[k]=p[j][k]-p[i][k];r+=d[k]*d[k];}r=1/(r*sqrt(r));for(int k=0;k<3;k++)a[k]+=d[k]*r;}for(int k=0;k<3;k++)f[i][k]=a[k];}
#pragma omp parallel for schedule(static,16)
 for(int i=0;i<N;i++)for(int k=0;k<3;k++){v[i][k]+=1e-6*f[i][k];p[i][k]+=v[i][k];}}
 unsigned long h=1469598103934665603UL;unsigned char*c=(void*)p;for(size_t i=0;i<N*24;i++)h=(h^c[i])*1099511628211UL;printf("hash %016lx\n",h);}
