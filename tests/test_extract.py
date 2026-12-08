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
    assert calls(found["Box.size #2"]) == {("_check", "self", None), ("make", "other", "Box"), ("v", "ref", None)}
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
