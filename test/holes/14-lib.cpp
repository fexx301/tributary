// clang++ -shared -fPIC 14-lib.cpp -o libtable.so
#include <vector>
std::vector<double> table(4096); // made by a constructor that runs before tributary.so's: in libc's heap
