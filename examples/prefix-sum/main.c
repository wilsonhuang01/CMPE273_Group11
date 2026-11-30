#include <stdio.h>

/* Print the inclusive prefix sum of a bounded integer sequence. */
int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 1 || count > 128000) return 1;
    long long total = 0;
    for (int i = 0; i < count; ++i) {
        int value;
        if (scanf("%d", &value) != 1 || value < -1000000 || value > 1000000) return 1;
        total += value;
        printf("%s%lld", i == 0 ? "" : " ", total);
    }
    printf("\n");
    return 0;
}
