/* The upstream console probe closes stdout; signal success on stderr. */
#include <stdio.h>
extern int os9_test_main(void);
int main(void)
{
    int result = os9_test_main();
    if (result) return result;
    if (fputs("OS9CONSOLE PASS\r", stderr) < 0 || fflush(stderr)) return 1;
    return 0;
}
