# Twelve programs that others wrote

XSBench, smallpt and G'MIC are what Tributary was built with, so they say little about the next program. This page is about twelve more. The list was written down on 25 December 2026, before they were run, and none is taken off it for what comes out.

They are programs for Linux with OpenMP in C or C++, that can be had freely, are known in their field, and need no other library than libomp: seven small stand-ins for scientific codes, two benchmarks, and three programs that people use or read for themselves.

| Program | What it does | From |
|---|---|---|
| [RSBench](https://github.com/ANL-CESAR/RSBench) | How neutrons meet matter, by another way than XSBench | Argonne |
| [miniBUDE](https://github.com/UoB-HPC/miniBUDE) | Docks a molecule to a protein | Bristol |
| [lavaMD](https://github.com/yuhc/gpu-rodinia) | Particles in boxes, from the Rodinia suite | Virginia |
| [srad](https://github.com/yuhc/gpu-rodinia) | Takes the speckle out of an ultrasound picture, from Rodinia | Virginia |
| [CoMD](https://github.com/ECP-copa/CoMD) | Atoms of a metal | Los Alamos and others |
| [LULESH](https://github.com/LLNL/LULESH) | A shock wave in a gas | Livermore |
| [HPCG](https://github.com/HPCG-benchmark/hpcg) | Conjugate gradients, the other list of the TOP500 | Sandia, Tennessee |
| [STREAM](https://github.com/jeffhammond/STREAM) | How fast memory is | Virginia |
| [NPB EP](https://github.com/GMAP/NPB-CPP) | Random numbers in pairs, from the NAS benchmarks in C++ | PUCRS, after NASA |
| [FastTree](https://github.com/morgannprice/fasttree) | Family trees of genes | Berkeley |
| [tinyraytracer](https://github.com/ssloy/tinyraytracer) | A ray tracer in 256 lines, for learning | |
| [llama2.c](https://github.com/karpathy/llama2.c) | Runs a small language model | |

**Known before:** RSBench, lavaMD, srad, CoMD and LULESH had been tried the night before, with small problems and processes for copies. The first, second and fourth were shared out in part or whole, the others stayed at home, and no answer was wrong. miniBUDE had not been built. The other six had not been run.

**The rule.** Each is built with Clang from a fixed version, without a change to its sources, and run alone and then with the library, which is told nothing about it. Its output has to be the same, but for times and what is made from them. Where it sums floating-point numbers, it has to be what the program gives alone with as many threads as all copies have together. A program that stays at home is no failure, and its reason is given. One that gets another answer, crashes, or takes much longer than alone, is, and is written here with what became of it.
