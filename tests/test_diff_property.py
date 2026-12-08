"""Properties of the per-method diff, checked on many generated pairs of old and new code."""

import random

from prmap.analyze import diff_rows
from prmap.langs import Def

ALPHABET = ["a", "b", "c", "x = 1", "return y", ""]  # small, so old and new share lines often


def mk(lines, start):
    return Def("f.py", "python", "python", "f", None, "f", "function", start,
               start + len(lines) - 1, "\n".join(lines), "f()")


def test_rows_agree_with_the_code_they_describe():
    rng = random.Random(20261208)
    trivial = 0
    cases = 600
    for _ in range(cases):
        old = [rng.choice(ALPHABET) for _ in range(rng.randint(1, 14))]
        new = [l if rng.random() < 0.7 else rng.choice(ALPHABET) for l in old]
        if rng.random() < 0.3:
            new.insert(rng.randint(0, len(new)), rng.choice(ALPHABET))
        if rng.random() < 0.3 and len(new) > 1:
            new.pop(rng.randrange(len(new)))
        if old == new:
            trivial += 1
        o0, n0 = rng.randint(1, 50), rng.randint(1, 50)
        rows, plus, minus = diff_rows(mk(old, o0), mk(new, n0))

        # Lines added minus lines removed is the change in length.
        assert plus - minus == len(new) - len(old)
        assert plus == sum(1 for r in rows if r[0] == "a")
        assert minus == sum(1 for r in rows if r[0] == "d")
        # Every row's text is the line at the number it claims, on its side.
        last_o = last_n = 0
        for kind, o, n, text in rows:
            if kind in ("c", "d"):
                assert old[o - o0] == text and o > last_o
                last_o = o
            if kind in ("c", "a"):
                assert new[n - n0] == text and n > last_n
                last_n = n
    # Identical old and new would make the checks above pass without testing anything.
    assert trivial < cases * 0.2, f"{trivial} of {cases} cases were trivial"


def test_added_and_removed_methods_are_all_plus_or_all_minus():
    body = ["def f():", "    return 1"]
    rows, plus, minus = diff_rows(None, mk(body, 10))
    assert (plus, minus) == (2, 0) and [r[2] for r in rows] == [10, 11]
    rows, plus, minus = diff_rows(mk(body, 3), None)
    assert (plus, minus) == (0, 2) and [r[1] for r in rows] == [3, 4]
