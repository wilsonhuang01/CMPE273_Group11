#include <stdio.h>

/* Input: count in [0, 16384], then integers in [-1000000, 1000000]. */
static int values[16384];

int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 0 || count > 16384) return 1;
    for (int i = 0; i < count; ++i) {
        if (scanf("%d", &values[i]) != 1 || values[i] < -1000000 || values[i] > 1000000) return 1;
    }
    int distinct = 0;
    for (int i = 0; i < count; ++i) {
        int seen = 0;
        for (int j = 0; j < i; ++j) {
            if (values[j] == values[i]) seen = 1;
        }
        if (!seen) ++distinct;
    }
    printf("%d\n", distinct);
    return 0;
}
