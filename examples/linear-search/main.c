#include <stdio.h>

int main(void) {
    int count, target;
    if (scanf("%d %d", &count, &target) != 2 || count < 0 || count > 200000 ||
        target < -1000000 || target > 1000000) return 1;
    int first = -1;
    for (int i = 0; i < count; ++i) {
        int value;
        if (scanf("%d", &value) != 1 || value < -1000000 || value > 1000000) return 1;
        if (first == -1 && value == target) first = i;
    }
    printf("%d\n", first);
    return 0;
}
