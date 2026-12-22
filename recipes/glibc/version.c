/* Warren: the program check of recipes/glibc.  Linked against the glibc just
 * installed into %(destdir)s, it prints gnu_get_libc_version() and the
 * shared objects mapped into it, so the cook can show which libc.so.6 and
 * ld.so it ran with (the capsule's glibc is 2.44 too). */
#include <gnu/libc-version.h>
#include <stdio.h>
#include <string.h>

int main(void)
{
    char line[1024];
    FILE *maps = fopen("/proc/self/maps", "r");

    if (maps == NULL)
        return 1;
    printf("glibc %s\n", gnu_get_libc_version());
    while (fgets(line, sizeof line, maps) != NULL)
        if (strstr(line, ".so") != NULL)
            fputs(line, stdout);
    fclose(maps);
    return 0;
}
