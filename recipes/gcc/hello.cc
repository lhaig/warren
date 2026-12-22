// Warren: the C++ program check of recipes/gcc and check-stage1-chroot.sh.
// An exception (which needs the unwinder of libgcc_s), iostream and a
// container; then the libstdc++ and libgcc_s mapped into it, if /proc is
// mounted.
#include <algorithm>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

static void thrower(const std::vector<int> &v)
{
    std::string s = "thrown";
    for (int i : v)
        s += " " + std::to_string(i);
    throw std::runtime_error(s);
}

int main()
{
    std::vector<int> v{3, 1, 2};
    std::sort(v.begin(), v.end());
    try {
        thrower(v);
    } catch (const std::exception &e) {
        std::cout << "caught " << e.what() << std::endl;
    }
    std::ifstream maps("/proc/self/maps");
    for (std::string line; std::getline(maps, line);)
        if (line.find("libstdc++") != std::string::npos
            || line.find("libgcc_s") != std::string::npos)
            std::cout << line << std::endl;
    return 0;
}
