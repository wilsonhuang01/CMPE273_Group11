#include <stdio.h>

int main(void) {
    int count, frequencies[10] = {0};
    if (scanf("%d", &count) != 1 || count < 0 || count > 200000) return 1;
    for (int i = 0; i < count; ++i) {
        int digit;
        if (scanf("%d", &digit) != 1 || digit < 0 || digit > 9) return 1;
        ++frequencies[digit];
    }
    for (int digit = 0; digit < 10; ++digit) {
        printf("%s%d", digit == 0 ? "" : " ", frequencies[digit]);
    }
    printf("\n");
    return 0;
}
