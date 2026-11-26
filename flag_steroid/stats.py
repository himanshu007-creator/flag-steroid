"""Stats without SciPy (tested against spike/stats_reference.py). chi2_sf via the regularised upper incomplete gamma."""
import math


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2))


def _gammainc_upper_reg(a: float, x: float) -> float:
    if x <= 0:
        return 1.0
    if x < a + 1:  # series for P
        s = t = 1 / a
        n = 1
        while abs(t) > abs(s) * 1e-15 and n < 10000:
            t *= x / (a + n)
            s += t
            n += 1
        return 1 - s * math.exp(-x + a * math.log(x) - math.lgamma(a))
    tiny = 1e-300  # Lentz continued fraction for Q
    b = x + 1 - a
    c = 1 / tiny
    d = 1 / b
    h = d
    for i in range(1, 10000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1 / d
        de = d * c
        h *= de
        if abs(de - 1) < 1e-15:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def chi2_sf(x: float, df: int) -> float:
    return _gammainc_upper_reg(df / 2, x / 2)


def srm_p_value(observed: dict[str, int], expected_share: dict[str, float]) -> float | None:
    """Chi-square goodness of fit of observed identity counts against expected shares. None when not computable."""
    total = sum(observed.values())
    keys = [k for k in expected_share if expected_share[k] > 0]
    if total == 0 or len(keys) < 2 or any(total * expected_share[k] < 8 for k in keys):
        return None
    chi = sum((observed.get(k, 0) - total * expected_share[k]) ** 2 / (total * expected_share[k]) for k in keys)
    return chi2_sf(chi, len(keys) - 1)
