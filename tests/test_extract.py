"""What each language extractor finds: methods, their containers, and the calls inside them."""

from prmap.langs import extract


def defs(path, src):
    return {d.qual: d for d in extract(path, src.encode())}


def calls(d):
    return {(c.name, c.kind, c.hint) for c in d.calls}


def test_python_methods_decorators_and_duplicates():
    found = defs("m.py", '''
class Box:
    @property
    def size(self):
        return self._size

    @size.setter
    def size(self, v):
        self._check(v)
        Box.make(v)

def helper():
    return Box()
''')
    assert set(found) == {"Box.size", "Box.size #2", "helper"}
    assert found["Box.size"].start == 3  # the @property line (line 1 is blank), not the def line
    assert found["Box.size"].text.lstrip().startswith("@property")
    # Every name used as a value is a candidate ("ref"); resolve.py links the ones that are functions.
    made = {c for c in calls(found["Box.size #2"]) if c[1] != "ref"}
    assert made == {("_check", "self", None), ("make", "other", "Box")}
    assert ("v", "ref", None) in calls(found["Box.size #2"])
    assert calls(found["helper"]) == {("Box", "bare", None)}


def test_tsx_components_arrow_functions_and_jsx_calls():
    found = defs("v.tsx", '''
export const Row = ({ item }: Props) => <li>{format(item)}</li>;

export function List({ items }: { items: Item[] }) {
  return <ul>{items.map((i) => <Row item={i} />)}</ul>;
}

class Store {
  constructor(private api: Api) {}
  load = async () => this.api.get();
}
''')
    assert {"Row", "List", "Store.constructor", "Store.load"} <= set(found)
    assert ("Row", "bare", None) in calls(found["List"])
    assert found["Store.constructor"].kind == "constructor"


def test_signature_whitespace_is_collapsed():
    found = defs("r.ts", "function route(\n  path: string,\n  app: App,\n) {}\n")
    assert found["route"].signature == "route(path: string, app: App)"


def test_go_receivers_and_package_calls():
    found = defs("srv/s.go", '''
package srv
func (s *Server) Handle(r Req) error { s.log(r); return Validate(r) }
func (l *List[T]) Push(v T) { l.grow() }
func Validate(r Req) error { return nil }
''')
    assert {"Server.Handle", "List.Push", "Validate"} == set(found)
    assert {("log", "self", None), ("Validate", "bare", None)} <= calls(found["Server.Handle"])
    assert ("grow", "self", None) in calls(found["List.Push"])


def test_java_constructors_and_implicit_this():
    found = defs("O.java", '''
class OrderService {
  OrderService(Repo r) { this.r = r; }
  Order create(Cart c) { validate(c); repo.save(new Order(c)); return null; }
}
''')
    assert found["OrderService.OrderService"].kind == "constructor"
    assert {("validate", "self", None), ("Order", "ctor", None), ("save", "other", "repo")} <= calls(found["OrderService.create"])


def test_rust_impl_blocks_and_type_paths():
    found = defs("src/l.rs", '''
struct Limiter;
impl Limiter {
    pub fn new() -> Self { Limiter }
    pub fn allow(&mut self) -> bool { self.refill(); Limiter::new(); true }
    fn refill(&mut self) {}
}
''')
    assert {"Limiter.new", "Limiter.allow", "Limiter.refill"} == set(found)
    assert {("refill", "self", None), ("new", "other", "Limiter")} <= calls(found["Limiter.allow"])


def test_unsupported_files_yield_nothing():
    assert extract("notes.md", b"# hi") == []
    assert extract("types.d.ts", b"export declare function f(): void;") == []


def test_typescript_call_signatures_without_semicolons_do_not_hide_the_rest_of_the_file():
    # hono's factory file: consecutive generic call signatures made the grammar give up, and the
    # Factory class after them vanished (with it, the right target of factory.defineMiddleware()).
    from prmap.langs import extract_with_health
    src = b'''interface Get<E> {
  <K extends keyof E>(key: K): E[K]
  <K extends string>(key: K): unknown
}

export class Factory {
  defineMiddleware = <I>(m: I): I => m
  createApp() { return new App() }
}
'''
    found, health = extract_with_health("src/factory.ts", src)
    assert health == "recovered"
    assert {"Factory.defineMiddleware", "Factory.createApp"} <= {d.qual for d in found}
    assert next(d for d in found if d.qual == "Factory.createApp").start == 8  # line numbers stay true


def test_csharp_classes_properties_and_calls():
    found = defs("Shop/OrderService.cs", '''
public class OrderService {
    public OrderService(IRepo repo) { _repo = repo; }
    public int Count => _repo.Count();
    public string Plain { get; set; }
    public Order Create(Cart cart, string? coupon = null) {
        Validate(cart);
        var o = new Order<Line>(cart);
        this.Save(o);
        OrderService.Helper(1);
        items.ForEach(Process);
        return o;
    }
    private static int Helper(int x) => x * 2;
}
''')
    assert {"OrderService.OrderService", "OrderService.Count", "OrderService.Create", "OrderService.Helper"} == set(found)
    assert found["OrderService.OrderService"].kind == "constructor"
    assert {("Validate", "self", None), ("Order", "ctor", None), ("Save", "self", None),
            ("Helper", "other", "OrderService"), ("Process", "ref", None)} <= calls(found["OrderService.Create"])
    assert found["OrderService.Create"].signature == "Create(Cart cart, string? coupon = null): Order"


def test_java_enum_constants_and_anonymous_classes_name_their_methods():
    # gson: methods in enum constant bodies and anonymous TypeAdapters came out as "read #15".
    found = defs("TypeAdapters.java", '''
public final class TypeAdapters {
  public static final TypeAdapter<Number> LONG = new TypeAdapter<Number>() {
    public Number read(JsonReader in) { return in.nextLong(); }
  };
  enum Policy {
    DOUBLE { public Double readNumber(JsonReader in) { return in.nextDouble(); } },
    LAZY { public Number readNumber(JsonReader in) { return parse(in); } };
  }
  class Inner { void go() {} }
}
''')
    assert {"TypeAdapters.LONG.read", "TypeAdapters.Policy.DOUBLE.readNumber",
            "TypeAdapters.Policy.LAZY.readNumber", "TypeAdapters.Inner.go"} <= set(found)


def _kinds(path, src, qual):
    d = defs(path, src)[qual]
    return [(p.name, p.kind) for p in d.params]


def test_parameters_are_read_in_every_language():
    assert _kinds("a.py", "class C:\n    def f(self, a, b=1, *args, c, d=2, **kw):\n        pass\n", "C.f") == [
        ("a", "req"), ("b", "opt"), ("args", "var"), ("c", "kwreq"), ("d", "kwopt"), ("kw", "kwvar")]
    assert _kinds("a.ts", "function f(a: string, b?: number, c = 3, ...rest: string[]) {}\n", "f") == [
        ("a", "req"), ("b", "opt"), ("c", "opt"), ("rest", "var")]
    assert _kinds("a.go", "package p\nfunc F(a, b int, c string, d ...int) {}\n", "F") == [
        ("a", "req"), ("b", "req"), ("c", "req"), ("d", "var")]
    assert _kinds("A.java", "class A { void f(int a, String... more) {} }\n", "A.f") == [("a", "req"), ("more", "var")]
    assert _kinds("a.rs", "struct S;\nimpl S { fn f(&self, a: u8, b: &str) {} }\n", "S.f") == [("a", "req"), ("b", "req")]
    assert _kinds("A.cs", "class A { void F(int a, string? b = null, params int[] ids) {} }\n", "A.F") == [
        ("a", "req"), ("b", "opt"), ("ids", "var")]


def test_a_call_fits_a_signature_or_says_why_not():
    from prmap.langs import Call, Param, fit
    sig = [Param("cart", "req"), Param("coupon", "req"), Param("idempotency_key", "opt")]
    assert fit(sig, Call("f", "other", None, 1, args=2)) == (True, "")
    assert fit(sig, Call("f", "other", None, 1, args=1)) == (False, "leaves out coupon")
    assert fit(sig, Call("f", "other", None, 1, args=4))[0] is False
    assert fit(sig, Call("f", "other", None, 1, args=1, kwargs=("coupon",))) == (True, "")
    assert fit(sig, Call("f", "other", None, 1, args=2, kwargs=("idem",)))[1].startswith("passes idem=")
    assert fit(sig, Call("f", "other", None, 1, args=None)) == (None, "")


def test_calls_record_their_arguments_and_the_line_of_the_name():
    found = defs("a.py", "def g(x):\n    return (builder\n        .make(1, 2, key=3))\n")
    c = next(c for c in found["g"].calls if c.name == "make")
    assert (c.args, c.kwargs, c.line) == (2, ("key",), 3)
