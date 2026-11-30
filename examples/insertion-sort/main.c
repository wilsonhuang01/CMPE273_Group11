#include <stdio.h>

static int values[8192];

int main(void) {
    int count;
    if (scanf("%d", &count) != 1 || count < 1 || count > 8192) return 1;
    for (int i = 0; i < count; ++i) {
        if (scanf("%d", &values[i]) != 1 || values[i] < -1000000 || values[i] > 1000000) return 1;
    }
    for (int i = 1; i < count; ++i) {
        int value = values[i], j = i;
        while (j > 0 && values[j - 1] > value) {
            values[j] = values[j - 1];
            --j;
        }
        values[j] = value;
    }
    for (int i = 0; i < count; ++i) printf("%s%d", i == 0 ? "" : " ", values[i]);
    printf("\n");
    return 0;
}
