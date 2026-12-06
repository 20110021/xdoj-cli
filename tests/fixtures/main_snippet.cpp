#include <stdio.h>
double compute(int n);
int main()
{
    int n;
    scanf("%d", &n);
    printf("%.6f", compute(n));
    return 0;
}
