#include <stdio.h>
#include <stdlib.h>
#define W 1200
#define H 800
static int img[H][W];
int main(){ long total=0;
#pragma omp parallel for schedule(dynamic,4) reduction(+:total)
 for(int y=0;y<H;y++)for(int x=0;x<W;x++){double a=0,b=0,cr=-2.2+3.2*x/W,ci=-1.2+2.4*y/H;int k=0;while(k<800&&a*a+b*b<4){double t=a*a-b*b+cr;b=2*a*b+ci;a=t;k++;}img[y][x]=k;total+=k;}
 unsigned long h=1469598103934665603UL;for(int y=0;y<H;y++)for(int x=0;x<W;x++)h=(h^img[y][x])*1099511628211UL;
 printf("total %ld hash %016lx\n",total,h);}
