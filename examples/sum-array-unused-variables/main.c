#include <stdio.h>

/* Input: count in [0, 200000], then integers in [-1000000, 1000000]. */
int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 0 || count > 200000) return 1;

    long long total = 0;
    long long magnitude_sum = 0;
    int zero_count = 0;
    for (int i = 0; i < count; ++i) {
        int value;
        if (scanf("%d", &value) != 1 || value < -1000000 || value > 1000000) return 1;
        total += value;
        magnitude_sum += value < 0 ? -value : value;
        zero_count += value == 0;
    }
    (void)magnitude_sum;
    (void)zero_count;

    printf("%lld\n", total);
    return 0;
}
