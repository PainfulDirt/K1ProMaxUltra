// libgcc helpers Debian's mipsel gcc 12 calls but cannot link here: its
// libgcc.a is built for -mnan=legacy, the K1 needs -mnan=2008 (2026-12-13).
// Same semantics as libgcc: 0 if a < b, 1 if equal, 2 if a > b.
int __cmpdi2(long long a, long long b)
{
    return a < b ? 0 : (a > b ? 2 : 1);
}
