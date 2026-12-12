"""Tracing a change back to where outside code comes in: routes read from annotations, chains through the
repo's calls, and the text form an agent reads."""

import json

from conftest import box, make_repo, run
from prmap import cli
from prmap.entry import entry_of
from prmap.langs import extract
from prmap.model import Def
from prmap.text import as_text
from prmap.trace import MAX_HOPS, reach


def entries(path: str, src: str) -> dict:
    return {d.qual: entry_of(d) for d in extract(path, src.encode())}


def test_spring_and_jaxrs_routes_join_the_class_path_to_the_method_path():
    got = entries("OrderController.java", """
        @RestController
        @RequestMapping("projects/{projectCode}/orders")
        public class OrderController {
          @GetMapping(value = "/{code}", produces = "application/json") public Order one(long code) { return null; }
          @PostMapping() public Order create() { return null; }
          @DeleteMapping("{code}") public void remove() {}
          @RequestMapping(path = {"/sync", "/resync"}, method = {RequestMethod.POST, RequestMethod.PUT}) void sync() {}
          @GetMapping(produces = "text/csv") public String export() { return ""; }
          @Scheduled(fixedRate = 60000) void sweep() {}
          public static void main(String[] args) {}
          private void helper() {}
        }
        @Path("/reports") class Reports { @GET @Path("{id}") public String one() { return ""; } }
    """)
    assert got == {
        "OrderController.one": "GET /projects/{projectCode}/orders/{code}",
        "OrderController.create": "POST /projects/{projectCode}/orders",
        "OrderController.remove": "DELETE /projects/{projectCode}/orders/{code}",
        "OrderController.sync": "POST|PUT /projects/{projectCode}/orders/sync",
        "OrderController.export": "GET /projects/{projectCode}/orders",
        "OrderController.sweep": "scheduled job",
        "OrderController.main": "main",
        "OrderController.helper": None,
        "Reports.one": "GET /reports/{id}",
    }


def test_aspnet_and_flask_routes():
    cs = entries("OrdersController.cs", """
        [ApiController]
        [Route("api/[controller]")]
        public class OrdersController : ControllerBase {
          [HttpGet("{id}")] public IActionResult Get(int id) => Ok();
          [HttpPost] public IActionResult Create() => Ok();
          [HttpGet("/health")] public IActionResult Health() => Ok();
          [Route("[action]")] public IActionResult Sync() => Ok();
          private void Helper() {}
        }
    """)
    assert cs == {"OrdersController.Get": "GET /api/Orders/{id}", "OrdersController.Create": "POST /api/Orders",
                  "OrdersController.Health": "GET /health", "OrdersController.Sync": "ANY /api/Orders/Sync",
                  "OrdersController.Helper": None}
    py = entries("views.py", """
@app.route("/login", methods=["GET", "POST"])
def login(): pass

@router.post("/orders")
async def create(): pass

@shared_task
def send(): pass

@functools.cache
def helper(): pass
""")
    assert py == {"login": "GET|POST /login", "create": "POST /orders", "send": "task", "helper": None,
                  "(top level)": None}


SERVICE = """
public interface OrderService { Order place(Cart cart); }
"""
IMPL = """
public class OrderServiceImpl implements OrderService {
    private final Pricing pricing = new Pricing();
    public Order place(Cart cart) {
        long total = pricing.total(cart);
        return new Order(total);
    }
}
"""
PRICING_OLD = """
public class Pricing {
    public long total(Cart cart) { return cart.sum(); }
}
"""
PRICING_NEW = """
public class Pricing {
    public long total(Cart cart) { return cart.sum() - cart.discount(); }
}
"""
CONTROLLER = """
@RestController
@RequestMapping("/orders")
public class OrderController {
    private final OrderService orders;
    OrderController(OrderService orders) { this.orders = orders; }
    @PostMapping
    public Order create(@RequestBody Cart cart) {
        return orders.place(cart);
    }
}
"""
TEST = """
public class PricingTest {
    @Test void totals() { new Pricing().total(new Cart()); }
}
"""


def spring_repo(tmp_path):
    files = {"src/main/java/shop/OrderService.java": SERVICE, "src/main/java/shop/OrderServiceImpl.java": IMPL,
             "src/main/java/shop/OrderController.java": CONTROLLER, "src/test/java/shop/PricingTest.java": TEST}
    return make_repo(tmp_path / "shop", {**files, "src/main/java/shop/Pricing.java": PRICING_OLD},
                     {**files, "src/main/java/shop/Pricing.java": PRICING_NEW})


def test_a_change_deep_in_a_service_is_traced_to_its_route(tmp_path):
    m = run(spring_repo(tmp_path))
    r = box(m, "Pricing.total")["reach"]
    assert [e["label"] for e in r["ends"]] == ["POST /orders"]
    steps = r["ends"][0]["steps"]
    assert [(s["name"], s["call_line"]) for s in steps] == [("OrderController.create", 8), ("OrderServiceImpl.place", 4)]
    # The controller holds an OrderService, whose only implementation is OrderServiceImpl: a sure step,
    # still labelled with the interface it goes through.
    assert steps[0]["sure"] is True and steps[0]["via"] == "OrderService.place" and steps[1]["sure"] is True
    assert r["ends"][0]["sure"] is True
    assert r["tests"] == 1 and r["methods"] == 2 and not r["deeper"]


def defn(name: str, marks=(), path="src/A.java") -> Def:
    return Def(path, "java", "jvm", name, "A", f"A.{name}", "method", 1, 2, "", f"{name}()", marks=list(marks))


def test_a_chain_of_sure_links_is_chosen_over_a_shorter_one_with_a_guess():
    start, guess, sure1, sure2 = defn("changed"), defn("guess"), defn("b"), defn("c")
    route = defn("route", ['@GetMapping("/x")'])
    up = {id(guess): {id(route): (route, "sure", 10, None)},
          id(sure1): {id(sure2): (sure2, "sure", 20, None)},
          id(sure2): {id(route): (route, "sure", 11, None)}}
    r = reach(start, [(guess, "likely", 5, None), (sure1, "sure", 6, None)], up)
    (end,) = r["ends"]
    assert end["label"] == "GET /x" and end["sure"] is True
    assert [s["name"] for s in end["steps"]] == ["A.route", "A.c", "A.b"]


def test_tests_are_counted_not_followed_and_long_chains_stop():
    start = defn("changed")
    chain = [defn(f"m{i}") for i in range(MAX_HOPS + 3)]
    test = defn("testIt", path="src/test/java/ATest.java")
    up = {id(chain[i]): {id(chain[i + 1]): (chain[i + 1], "sure", 1, None)} for i in range(len(chain) - 1)}
    up[id(chain[0])][id(test)] = (test, "sure", 1, None)
    r = reach(start, [(chain[0], "sure", 1, None)], up)
    assert r["deeper"] is True and r["ends"] == [] and r["tests"] == 1 and r["methods"] == MAX_HOPS


def test_the_demo_traces_a_changed_service_to_its_routes(demo_model):
    r = box(demo_model, "OrderService.create_order")["reach"]
    assert {e["label"] for e in r["ends"]} == {"POST /checkout", "POST /admin/carts/import"}
    assert box(demo_model, "checkout")["reach"]["entry"] == "POST /checkout"


def test_text_lists_callers_and_routes_with_every_place_openable(demo_model, tmp_path, capsys):
    text = as_text(demo_model)
    assert "CHANGED OrderService.create_order" in text
    assert "is itself an entry point: POST /checkout" in text
    assert "! " in text  # the map's warnings come first
    # Each entry point is written once, numbered, with the calls down to every changed method it reaches;
    # a method names the entry points that reach it by number.
    assert text.count("POST /checkout: checkout routes.py:27") == 1
    entry = text[text.index("POST /checkout: checkout"):].split("\n\n")[0]
    assert "\n  -> OrderService.create_order routes.py:33  [CHANGED]\n    -> find_by_idempotency_key orders.py:9  [NEW]" in entry
    eid = text[text.index("POST /checkout: checkout") - 3:].split()[0]
    create = text[text.index("CHANGED OrderService.create_order"):].split("\n\n")[0]
    assert f"reached from E1, {eid} (" in create  # E1: POST /admin/carts/import
    # Files are named by their last part; the full paths of only the files named are listed at the end.
    body, legend = text.split("Files named above:\n")
    assert "  routes.py = shop/api/routes.py" in legend
    assert all(f" {line.split(' = ')[0].strip()}:" in body for line in legend.strip().splitlines())
    # A saved map reads back as the same text.
    saved = tmp_path / "map.json"
    saved.write_text(json.dumps(demo_model))
    assert cli.main(["text", str(saved)]) == 0
    assert capsys.readouterr().out == text
    assert cli.main(["text", str(tmp_path / "missing.json")]) == 1
