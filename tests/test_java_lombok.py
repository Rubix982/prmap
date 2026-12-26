"""Getters that Lombok writes have no source, so their type is the field's (dolphinscheduler #18907)."""
from test_rust_calls_through_traits import who_calls

CODE = {
    "Box.java": "public class Box { void check(int e) {} }",
    "Crate.java": "public class Crate { void check(int e) {} }",
    "Bag.java": "public class Bag { void check(int e) {} }",
    "Config.java": "@Data\npublic class Config { private Box innerBox = new Box(); private Crate crate; public Bag getCrate() { return null; } }",
    "Use.java": "class Use { void a(Config c) { c.getInnerBox().check(1); }\n void b(Config c) { c.getCrate().check(1); } }",
}


def test_a_getter_lombok_writes_gives_the_field():
    got = who_calls(CODE, "check")
    assert got == {"Box": {"Use.a": "sure"}, "Bag": {"Use.b": "sure"}}  # a getter that is written wins over the field
