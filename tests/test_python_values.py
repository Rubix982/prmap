"""Python: what a value is after the everyday steps between making it and calling a method on it. Each was missed
on a real PR (httpx #3927), or stands next to one that was. `Other` has the same methods, so a link found by the
name alone is not enough."""

import pytest

from conftest import make_repo, run


def links_of(path, files: dict, changed: dict | None = None, whole: bool = False) -> dict:
    """caller -> {(method it is linked to, confidence)}; every method counts as new unless `changed` says which are."""
    base, head = ({"README.md": "x"}, files) if changed is None else (files, {**files, **changed})
    m = run(make_repo(path / "r", base, head))
    out: dict = {}
    for b in m["boxes"]:
        for c in b["callers"]:
            out.setdefault(c["name"], set()).add((b["qual"], c["confidence"]))
    return m if whole else out


LIB = """import typing
class Url:
    def __init__(self, u, params=None): self.u = u
    @property
    def host(self): return self.u
    def go(self): return 1
class Other:
    @property
    def host(self): return 2
    def go(self): return 2
class Req:
    def __init__(self, url, params=None):
        self.url = Url(url) if params is None else Url(url, params=params)
    def own(self): return self.url.host
class Many:
    def __init__(self, urls: typing.Sequence[Url]) -> None:
        self.urls = list(reversed(urls))
        self.mixed = Url(1)
    def spoil(self): self.mixed = Other()
    def comprehension(self): return any(u.host for u in self.urls)
    def indexed(self, i):
        u = self.urls[i]
        return u.go()
def pair() -> tuple[Url, Other]: ...
def field_of_a_parameter(r: Req): return r.url.host
"""
CASES = {
    "in_enumerate": ("xs: list[Url]", "for i, x in enumerate(xs): x.go()"),
    "in_zip": ("xs: list[Other], ys: list[Url]", "for x, y in zip(xs, ys): y.go()"),
    "in_items": ("xs: dict[str, Url]", "for k, x in xs.items(): x.go()"),
    "in_values": ("xs: dict[str, Url]", "for x in xs.values(): x.go()"),
    "in_nested_unpacking": ("xs: dict[str, Url]", "for i, (k, x) in enumerate(xs.items()): x.go()"),
    "from_next": ("xs: list[Url]", "next(iter(xs)).go()"),
    "from_max": ("xs: list[Url]", "max(xs, key=len).go()"),
    "from_a_list": ("", "for x in [Url(1), Url(2)]: x.go()"),
    "from_a_dict": ("", "d = {'a': Url(1)}; d['a'].go()"),
    "from_a_comprehension": ("xs", "ys = [Url(x) for x in xs]\n    for y in ys: y.go()"),
    "or_a_new_one": ("x: Url | None", "y = x or Url(1); y.go()"),
    "unpacked": ("", "a, b = pair(); a.go()"),
    "unpacked_in_place": ("", "a, b = Url(1), Other(); a.go()"),
}


@pytest.fixture(scope="module")
def links(tmp_path_factory):
    uses = "from lib import *\n" + "".join(f"def {k}({p}):\n    {body}\n" for k, (p, body) in CASES.items()) + \
        "def another_type(xs: dict[str, int]):\n    for x in xs.values(): x.go()\n" \
        "def given_two_types(m: Many): m.mixed.go()\n"
    return links_of(tmp_path_factory.mktemp("py"), {"lib.py": LIB, "uses.py": uses})


@pytest.mark.parametrize("case", CASES)
def test_the_type_is_followed(links, case):
    assert ("Url.go", "sure") in links[case] and not any(to.startswith("Other.go") for to, _ in links[case])


@pytest.mark.parametrize("caller, to", [("Req.own", "Url.host"), ("Many.comprehension", "Url.host"),
                                        ("Many.indexed", "Url.go"), ("field_of_a_parameter", "Url.host")])
def test_fields_typed_by_what_they_are_given(links, caller, to):
    assert (to, "sure") in links[caller]


@pytest.mark.parametrize("caller", ["another_type", "given_two_types"])
def test_no_type_no_solid_line(links, caller):
    assert not any(conf == "sure" and to.endswith(".go") for to, conf in links.get(caller, ()))


def test_a_changed_override_keeps_its_caller_among_many(tmp_path):
    """django-rest-framework #10149: the changed one of 29 overrides came after the first eight by file name."""
    files = {"base.py": "class Field:\n    def run(self, d): return self.to_value(d)\n    def to_value(self, d): raise NotImplementedError\n"}
    files |= {f"f{i:02}.py": f"from base import Field\nclass F{i}(Field):\n    def to_value(self, d): return {i}\n" for i in range(20)}
    got = links_of(tmp_path, files, {"f19.py": files["f19.py"].replace("return 19", "return -19")})
    assert ("F19.to_value", "likely") in got["Field.run"]


def test_a_call_that_never_fitted_is_not_a_break(tmp_path):
    """gpustack #7595: a test's stand-in for the declared type, passed before the PR as after it."""
    lib = "class Worker: pass\ndef show(w: Worker, me: bool): return w\n"
    use = "from lib import show\nclass Fake: pass\ndef use():\n    f = Fake()\n    show(f, True)\ndef short():\n    show()\n"
    m = links_of(tmp_path, {"lib.py": lib, "use.py": use},
                 {"lib.py": lib.replace("me: bool", "me: bool, extra: int = 0").replace("return w", "return [w]")}, whole=True)
    fits = {c["name"]: c["fit"] for b in m["boxes"] if b["qual"] == "show" for c in b["callers"]}
    assert fits["use"] != "breaks"
