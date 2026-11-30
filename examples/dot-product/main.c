#include <stdio.h>

/* Input: count in [0, 200000], then count pairs in [-1000000, 1000000]. */
int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 0 || count > 200000) return 1;
    long long total = 0;
    for (int i = 0; i < count; ++i) {
        int a, b;
        if (scanf("%d %d", &a, &b) != 2 || a < -1000000 || a > 1000000 ||
            b < -1000000 || b > 1000000) return 1;
        total += (long long)a * b;
    }
    printf("%lld\n", total);
    return 0;
}
