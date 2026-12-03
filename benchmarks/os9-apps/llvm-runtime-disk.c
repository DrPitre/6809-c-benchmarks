/* Run the upstream disk probe, then check redirected standard streams. */
#include <stdio.h>
#include <string.h>
extern int os9_test_main(void);
int main(void)
{
    char line[8];
    int result = os9_test_main();
    if (result) return result;
    if (!fgets(line, sizeof line, stdin) || strcmp(line, "one\r") ||
        !fgets(line, sizeof line, stdin) || strcmp(line, "two\r") ||
        fgets(line, sizeof line, stdin) || !feof(stdin)) return 1;
    if (fputs("OS9TEXT PASS\r", stdout) < 0 || fflush(stdout) ||
        fputs("OS9TEXT STDERR\r", stderr) < 0 || fflush(stderr)) return 2;
    return 0;
}
