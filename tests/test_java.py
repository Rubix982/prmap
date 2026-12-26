"""Java: which method a call means, where the name alone does not say: the lambdas and method references that code is
handed as, classes that share a name, overloads, inherited generics, and what the JDK's own methods give back. Each case
is one method of one small repo, so a missing or false link names the pattern that broke."""

import json

import pytest
from conftest import make_repo, run

LIB = {
    "app/Item.java": """package app;
public class Item {
  public Item() { /*0*/ }
  public boolean matches(String id) { return true; /*0*/ }
  public String name() { return ""; /*0*/ }
  public Item parent() { return this; /*0*/ }
  public void save() { /*0*/ }
  public int rank() { return 1; /*0*/ }
  public static Item make(String s) { return null; /*0*/ }
}
""",
    "app/Other.java": """package app;
public class Other {
  public void save() { /*0*/ }
  public String name() { return ""; /*0*/ }
  public int rank() { return 1; /*0*/ }
  public Other parent() { return this; /*0*/ }
}
""",
    "app/Repo.java": """package app;
import java.util.*;
import java.util.function.*;
public class Repo<T extends Item> {
  T item; List<T> items = new ArrayList<>();
  public T first() { return items.get(0); /*0*/ }
  public Optional<T> find(String id) { return Optional.empty(); /*0*/ }
  static <X extends Item> Repo<X> of(X x) { return new Repo<>(); /*0*/ }
  void each(Consumer<? super T> c) { /*0*/ }
  static class Builder { Builder name(String s) { return this; /*0*/ } Repo<Item> build() { return null; /*0*/ } }
  static Builder builder() { return new Builder(); /*0*/ }
}
""",
    "app/Shop.java": """package app;
public class Shop {
  static class Builder { Builder name(String s) { return this; /*0*/ } Shop build() { return null; /*0*/ } }
  static Builder builder() { return new Builder(); /*0*/ }
  void open() { /*0*/ }
}
""",
    "app/Base.java": """package app;
import java.util.List;
abstract class Base<T> {
  protected T one;
  protected static final Item SHARED = new Item();
  Base() { /*0*/ }
  Base(int n) { /*0*/ }
  T get() { return one; /*0*/ }
  List<T> all() { return null; /*0*/ }
  void hook() { /*0*/ }
}
""",
    "app/Box.java": """package app;
class Box<T> {
  final T v;
  Box(T v) { this.v = v; }
  T get() { return v; }
  <R> Box<R> map(java.util.function.Function<? super T, ? extends R> f) { return new Box<>(f.apply(v)); }
}
""",
    "app/Handler.java": """package app;
interface Handler<T> { void handle(T t, Ctx c); }
""",
    "app/Ctx.java": """package app;
class Ctx { void log(String s) { /*0*/ } Item item() { return null; /*0*/ } }
""",
    "app/Bus.java": """package app;
class Bus { Handler<Item> last; void on(String t, Handler<Item> h) { /*0*/ } void emit(String t) { /*0*/ } }
""",
    "app/Event.java": """package app;
sealed interface Event permits Created, Gone {}
""",
    "app/Created.java": """package app;
record Created(Item item, int n) implements Event { void fire() { /*0*/ } }
""",
    "app/Gone.java": """package app;
record Gone(String id) implements Event { Gone(int n) { this("" + n); /*0*/ } void fire() { /*0*/ } }
""",
    "app/Pair.java": """package app;
record Pair<A, B>(A left, B right) { }
""",
    "app/Mode.java": """package app;
enum Mode {
  FAST("f") { @Override int cost() { return 2; /*0*/ } }, SLOW("s");
  Mode(String s) { /*0*/ }
  int cost() { return 1; /*0*/ }
}
""",
    "app/Speed.java": """package app;
enum Speed { FAST { @Override int cost() { return 9; /*0*/ } }; int cost() { return 8; /*0*/ } }
""",
    "app/Util.java": """package app;
class Util extends UtilBase { static <T> T check(T t) { return t; /*0*/ } }
""",
    "app/UtilBase.java": """package app;
class UtilBase { static int twice(int x) { return x; /*0*/ } }
""",
    "app/Bad.java": """package app;
class Bad extends RuntimeException { void report() { /*0*/ } }
""",
    "app/Test.java": """package app;
class Test { void run() { /*0*/ } static Test of() { return null; /*0*/ } }
""",
    "app/Over.java": """package app;
class Over {
  void f(int x) { /*0*/ }
  void f(long x) { /*0*/ }
  void f(Integer x) { /*0*/ }
  void f(Object x) { /*0*/ }
  void f(Object... x) { /*0*/ }
  void f(char c) { /*0*/ }
  void f(String s) { /*0*/ }
  void g(double d) { /*0*/ }
  void g(Object o) { /*0*/ }
  void h(Object o) { /*0*/ }
  void h(Item i) { /*0*/ }
  void k(java.util.List<Item> l) { /*0*/ }
  void k(java.util.Collection<Item> l) { /*0*/ }
  void m(Runnable r) { /*0*/ }
  void m(java.util.concurrent.Callable<Item> c) { /*0*/ }
  void n(int a, Object... r) { /*0*/ }
  void n(int a, int b) { /*0*/ }
}
""",
}
HEAD = """package app;
import java.util.*;
import java.util.concurrent.*;
import java.util.function.*;
import java.util.stream.*;
import org.junit.Test;
import static app.Util.*;
import static java.util.stream.Collectors.toList;
class Use extends Base<Item> {
  Repo<Item> repo; Supplier<Item> made; ExecutorService pool; Bus bus; List<Item> xs; Map<String, Item> m; Item item; Other other;
  Ctx ctx; Over o; Object any; Test lib;
"""
CASES = {  # a method body -> what it reaches
    # lambdas and method references
    "optional_lambda": ('repo.find("x").ifPresent(i -> i.save());', "Repo.find Item.save"),
    "method_reference": ('repo.find("x").map(Item::parent).orElseThrow().save();', "Repo.find Item.parent Item.save"),
    "constructor_reference": ("Supplier<Item> s = Item::new;", "Item.Item"),
    "this_reference": ('new Thread(this::local).start();', "Use.local"),
    "field_reference": ("xs.forEach(this.item::matches2); Runnable r = item::save;", "Item.save"),
    "own_callback": ("repo.each(i -> i.save());", "Repo.each Item.save"),
    "own_interface": ('bus.on("a", (i, c) -> { i.save(); c.log(""); });', "Bus.on Item.save Ctx.log"),
    "to_a_variable": ("Function<Item, String> f = i -> i.name();", "Item.name"),
    "to_a_field": ("bus.last = (i, c) -> i.save();", "Item.save"),
    "cast": ("((Consumer<Item>) i -> i.save()).accept(null);", "Item.save"),
    "comparator": ("xs.sort((p, q) -> p.rank() - 1);", "Item.rank"),
    "nested_comparing": ("xs.sort(Comparator.comparing(i -> i.name()));", "Item.name"),
    "nested_comparing_int": ("xs.stream().sorted(Comparator.comparingInt(i -> i.rank())).toList().get(0).save();", "Item.rank Item.save"),
    # what the JDK gives back
    "grouped": ("xs.stream().collect(Collectors.groupingBy(Item::name)).forEach((k, v) -> v.get(0).save());", "Item.name Item.save"),
    "to_map": ("xs.stream().collect(Collectors.toMap(i -> i.name(), i -> i)).values().forEach(i -> i.save());", "Item.name Item.save"),
    "static_to_list": ("xs.stream().map(i -> i.parent()).collect(toList()).get(0).save();", "Item.parent Item.save"),
    "flat_map": ("xs.stream().flatMap(i -> Stream.of(i.parent())).forEach(i -> i.save());", "Item.parent Item.save"),
    "mapped_strings": ('Stream.of("a").map(Item::make).forEach(x -> x.save());', "Item.make Item.save"),
    "future": ("pool.submit(() -> repo.first()).get().save();", "Repo.first Item.save"),
    "completable": ("CompletableFuture.supplyAsync(() -> repo.first()).thenApply(i -> i.parent()).thenAccept(i -> i.save());",
                    "Repo.first Item.parent Item.save"),
    "entry_set": ("for (Map.Entry<String, Item> e : m.entrySet()) e.getValue().save();", "Item.save"),
    "iterator": ("Iterator<Item> it = m.values().iterator(); it.next().save();", "Item.save"),
    "for_var": ("for (var x : xs) x.save();", "Item.save"),
    "array": ("Item[][] g = null; g[0][1].save();", "Item.save"),
    # types from patterns, generics and what is around
    "instance_of": ("if (any instanceof Item i && i.rank() > 1) i.save();", "Item.rank Item.save"),
    "not_instance_of": ("if (!(any instanceof Item i)) return; i.save();", "Item.save"),
    "two_patterns": ("if (any instanceof Item i) i.save(); else if (any instanceof Other i) i.name();", "Item.save Other.name"),
    "switch_patterns": ("switch ((Event) any) { case Created c -> c.fire(); case Gone c -> c.fire(); }", "Created.fire Gone.fire"),
    "record_pattern": ("if (any instanceof Created(Item i, var n)) i.save();", "Item.save"),
    "record_part": ("new Created(item, 1).item().save();", "Item.save"),
    "record_generic": ("new Pair<>(item, ctx).left().save();", "Item.save"),
    "record_own_constructor": ('new Gone("a");', ""),
    "record_written_constructor": ("new Gone(1);", "Gone.Gone"),
    "diamond": ("new Box<>(item).get().save();", "Item.save"),
    "diamond_mapped": ("new Box<>(item).map(x -> new Box<>(x)).get().get().save();", "Item.save"),
    "inherited_generic": ("get().save();", "Base.get Item.save"),
    "inherited_generic_list": ("all().forEach(x -> x.save());", "Base.all Item.save"),
    "inherited_field": ("one.save();", "Item.save"),
    "catch": ("try { } catch (Bad x) { x.report(); }", "Bad.report"),
    "switch_value": ('var q = switch (1) { case 1 -> repo.first(); default -> Item.make(""); }; q.save();', "Repo.first Item.make Item.save"),
    "local_named_like_a_method": ("int local = 1; local();", "Use.local"),
    "class_called_cls": ("Item cls = null; cls.save();", "Item.save"),
    # who is meant
    "builder_of_repo": ('Repo.builder().name("").build().first();', "Repo.builder Repo.Builder.name Repo.Builder.build Repo.first"),
    "builder_of_shop": ('Shop.builder().name("").build().open();', "Shop.builder Shop.Builder.name Shop.Builder.build Shop.open"),
    "library_class_of_that_name": ("lib.run(); Test.of();", ""),
    "static_import": ("check(item).save();", "Util.check Item.save"),
    "static_import_inherited": ("twice(1);", "UtilBase.twice"),
    "anonymous": ("new Base<Item>() { void go() { hook(); super.get(); } };", "Base.Base Base.hook Base.get"),
    "anonymous_own": ("new Base<Item>() { void local() { } void go() { local(); } };", "Base.Base"),
    "enum_constant": ("Mode.FAST.cost();", "Mode.FAST.cost"),
    "enum_constant_plain": ("Mode.SLOW.cost();", "Mode.cost"),
    "enum_value_of": ('Mode.valueOf("FAST").cost();', "Mode.cost"),
    # overloads
    "int": ("o.f(1);", "Over.f"), "long": ("o.f(1L);", "Over.f #2"), "boxed": ("Integer b = 1; o.f(b);", "Over.f #3"),
    "byte": ("byte b = 1; o.f(b);", "Over.f"), "char": ("o.f('c');", "Over.f #6"), "text": ('o.f("s");', "Over.f #7"),
    "object": ("o.f(item);", "Over.f #4"), "varargs": ("o.f(1, 2);", "Over.f #5"), "decimal": ("o.f(1.5);", "Over.f #4"),
    "sum": ("o.f(1 + 2L);", "Over.f #2"), "joined": ('o.f("a" + 1);', "Over.f #7"), "size": ("o.f(xs.size());", "Over.f"),
    "cast_long": ("o.f((long) 3);", "Over.f #2"), "widened": ("o.g(1);", "Over.g"), "not_unboxed": ("Integer b = 1; o.g(b);", "Over.g #2"),
    "null": ("o.h(null);", "Over.h #2"), "nearest": ("o.k(new ArrayList<Item>());", "Over.k"),
    "runnable": ("o.m(() -> item.save());", "Over.m Item.save"), "callable": ("o.m(() -> item);", "Over.m #2"),
    "two_ints": ("o.n(1, 2);", "Over.n #2"), "rest_left_out": ("o.n(1);", "Over.n"),
}
# Overloads are numbered in the map; Item's save and Other's are told apart by the class.


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    use = HEAD + "".join(f"  void {n}_() throws Exception {{ {body} }}\n" for n, (body, _) in CASES.items()) + "  void local() { /*0*/ }\n}\n"
    files = {**LIB, "app/Use.java": use, "app/More.java": MORE}
    changed = {f: t.replace("/*0*/", "/*1*/") for f, t in files.items()}
    return run(make_repo(tmp_path_factory.mktemp("java") / "r", files, changed))


MORE = """package app;
class More extends Base<Item> {
  final Repo<Item> repo = new Repo<>();
  Item early = repo.first();
  More() { super(1); }
  More(int n) { this(); /*0*/ }
  More(String s) { this(1); }
  void shared() { SHARED.save(); }
  @Override void hook() { super.hook(); }
  class Inner {
    void outer() { repo.first(); own(); }
    void hook() { More.this.own(); }
  }
  void own() { /*0*/ }
}
"""


def _links(m: dict, path: str) -> dict:
    out: dict = {}
    for b in m["boxes"]:
        for c in b["callers"]:
            if c["path"] == path and not c["via"]:
                out.setdefault(c["name"], set()).add(b["qual"] + ("" if c["confidence"] == "sure" else "?"))
    return out


@pytest.mark.parametrize("name", CASES)
def test_reaches(model, name):
    want = {w.replace("@", " ") for w in CASES[name][1].replace(" #", "@#").split()}
    assert _links(model, "app/Use.java").get(f"Use.{name}_", set()) == want


@pytest.mark.parametrize("caller, want", {
    "More.More": {"Base.Base #2"}, "More.More #2": None, "More.More #3": {"More.More #2"}, "More.shared": {"Item.save"},
    "More.hook": {"Base.hook"}, "More.Inner.outer": {"Repo.first", "More.own"}, "More.Inner.hook": {"More.own"},
}.items())
def test_classes_around_and_above(model, caller, want):
    assert _links(model, "app/More.java").get(caller) == want


def test_a_field_initialiser_is_linked(model):
    first = next(b for b in model["boxes"] if b["qual"] == "Repo.first")
    assert any(c["path"] == "app/More.java" and c["line"] == 4 or c["path"] == "app/More.java" and c.get("call_line") == 4
               for c in first["callers"])


def test_enum_constants_run_the_constructor(model):
    made = next(b for b in model["boxes"] if b["qual"] == "Mode.Mode")
    assert [c["path"] for c in made["callers"]] == ["app/Mode.java"]


def test_the_marks_that_tell_classes_apart_are_not_shown(model):
    assert "ǂ" not in json.dumps(model, ensure_ascii=False, default=str)
