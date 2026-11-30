#include <stdio.h>

/* Input: count in [1, 200000], then integers in [-1000000, 1000000]. */
int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 1 || count > 200000) return 1;
    int minimum = 1000000, maximum = -1000000;
    long long sum = 0;
    for (int i = 0; i < count; ++i) {
        int value;
        if (scanf("%d", &value) != 1 || value < -1000000 || value > 1000000) return 1;
        if (value < minimum) minimum = value;
        if (value > maximum) maximum = value;
        sum += value;
    }
    printf("%d %d %lld\n", minimum, maximum, sum);
    return 0;
}
