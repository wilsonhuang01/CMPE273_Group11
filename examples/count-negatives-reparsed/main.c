#include <stdio.h>
#include <stdlib.h>

/* Input: count in [0, 200000], then integers in [-1000000, 1000000]. */
int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 0 || count > 200000) return 1;

    int negatives = 0;
    for (int i = 0; i < count; ++i) {
        int value;
        if (scanf("%d", &value) != 1 || value < -1000000 || value > 1000000) return 1;

        char decimal[16];
        snprintf(decimal, sizeof decimal, "%d", value);
        long reparsed_value = strtol(decimal, NULL, 10);
        negatives += reparsed_value < 0;
    }

    printf("%d\n", negatives);
    return 0;
}
