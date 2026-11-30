#include <stdio.h>

#define MAX_SIZE 128
static int a[MAX_SIZE][MAX_SIZE], b[MAX_SIZE][MAX_SIZE];

/* Input: size in [1, 128], then two square matrices with entries in [-1000, 1000]. */
int main(void) {
    int size;
    if (scanf("%d", &size) != 1 || size < 1 || size > MAX_SIZE) return 1;
    for (int matrix = 0; matrix < 2; ++matrix) {
        for (int i = 0; i < size; ++i) {
            for (int j = 0; j < size; ++j) {
                int value;
                if (scanf("%d", &value) != 1 || value < -1000 || value > 1000) return 1;
                if (matrix == 0) a[i][j] = value;
                else b[i][j] = value;
            }
        }
    }
    for (int i = 0; i < size; ++i) {
        for (int j = 0; j < size; ++j) {
            long long total = 0;
            for (int k = 0; k < size; ++k) total += (long long)a[i][k] * b[k][j];
            printf("%s%lld", j == 0 ? "" : " ", total);
        }
        printf("\n");
    }
    return 0;
}
