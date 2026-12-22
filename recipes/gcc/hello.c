/* Warren: the C program check of recipes/gcc and check-stage1-chroot.sh. */
#include <stdio.h>

int main(void)
{
    printf("hello from stage-1 gcc %s\n", __VERSION__);
    return 0;
}
