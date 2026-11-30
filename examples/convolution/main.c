#include <stdio.h>

static int a[1024], b[1024];
static long long result[2047];

int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 1 || count > 1024) return 1;
    for (int i = 0; i < count; ++i) {
        if (scanf("%d", &a[i]) != 1 || a[i] < -1000 || a[i] > 1000) return 1;
    }
    for (int i = 0; i < count; ++i) {
        if (scanf("%d", &b[i]) != 1 || b[i] < -1000 || b[i] > 1000) return 1;
    }
    for (int i = 0; i < count; ++i) {
        for (int j = 0; j < count; ++j) result[i + j] += (long long)a[i] * b[j];
    }
    for (int i = 0; i < 2 * count - 1; ++i) printf("%s%lld", i == 0 ? "" : " ", result[i]);
    printf("\n");
    return 0;
}
