"""Free popularity signals from App Store autocomplete.

The fewer letters someone has to type before Apple suggests a term, and the
higher it sits in that list, the more people search for it. For a term we
find the shortest prefix at which Apple suggests it (binary search over the
prefix length, about 4-5 requests, shared across terms through the cache).
"""

import re

import apple


def norm(t):
    return " ".join(re.sub(r"[^\w\s]", "", t.lower()).split())


def _shown(term, prefix, store, cached_only):
    got = apple.cached_only("hints", f"{store}|{prefix.lower()}") if cached_only else apple.hints(prefix, store)
    if got is None:
        raise LookupError(prefix)
    got = [norm(g) for g in got]
    return got.index(norm(term)) if norm(term) in got else None


def hint_signal(term, store="us", cached_only=False):
    """{"depth": letters typed before Apple suggests it (None = never),
        "pos": its place in that list (0 = first), "len": term length}."""
    term = " ".join(term.lower().split())
    n = len(term)
    full = _shown(term, term, store, cached_only)
    if full is None:
        return {"depth": None, "pos": None, "len": n}
    lo, hi, best = 1, n, (n, full)  # hi is known to show the term
    while lo < hi:
        mid = (lo + hi) // 2
        prefix = term[:mid].rstrip()
        p = _shown(term, prefix, store, cached_only)
        if p is not None:
            hi, best = mid, (len(prefix), p)
        else:
            lo = mid + 1
    return {"depth": best[0], "pos": best[1], "len": n}
