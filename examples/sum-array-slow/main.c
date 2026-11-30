#include <stdio.h>

/* Input: count in [0, 16384], then integers in [-1000000, 1000000]. */
static int values[16384];

int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 0 || count > 16384) return 1;
    for (int i = 0; i < count; ++i) {
        if (scanf("%d", &values[i]) != 1 || values[i] < -1000000 || values[i] > 1000000) return 1;
    }
    for (int pass = 0; pass < count - 1; ++pass) {
        for (int j = 0; j < count - pass - 1; ++j) {
            if (values[j] > values[j + 1]) {
                int temporary = values[j];
                values[j] = values[j + 1];
                values[j + 1] = temporary;
            }
        }
    }
    long long total = 0;
    for (int i = 0; i < count; ++i) total += values[i];
    printf("%lld\n", total);
    return 0;
}
