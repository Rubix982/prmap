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


def test_a_route_whose_handler_calls_another_routes_handler_is_traced_too(tmp_path):
    # DolphinScheduler #18561: batch-start-workflow-instance calls start-workflow-instance's own handler, and the
    # walk had stopped at the first route it met.
    ctrl = """
        @RestController
        @RequestMapping("/runs")
        public class RunController {
          private Runner runner;
          @PostMapping("/start") public String start(String code) { return runner.go(code); }
          @PostMapping("/batch-start") public String batchStart(String codes) { return start(codes); }
          public static void main(String[] args) { new RunController().start("x"); }
        }
    """
    runner = "public class Runner { public String go(String c) { return c; } }"
    root = make_repo(tmp_path / "r", {"src/RunController.java": ctrl, "src/Runner.java": runner},
                     {"src/RunController.java": ctrl, "src/Runner.java": runner.replace("return c;", "return c.trim();")})
    r = box(run(root), "Runner.go")["reach"]
    assert sorted(e["label"] for e in r["ends"]) == ["POST /runs/batch-start", "POST /runs/start", "main"]


def test_a_step_a_literal_flag_rules_out_is_kept_as_unlikely(tmp_path):
    # DolphinScheduler #18284: batch-copy reached the changed updateDagDefine through the move branch of a shared
    # method, which a copy request (isCopy=true) never takes.
    svc = """
        @RestController
        @RequestMapping("/defs")
        public class DefController {
          private Store store;
          @PostMapping("/copy") public void copy(String c) { batch(c, true); }
          @PostMapping("/move") public void move(String c) { batch(c, false); }
          @PostMapping("/both") public void both(String c, boolean f) { batch(c, f); }
          void batch(String c, boolean isCopy) {
            if (isCopy) {
              store.create(c);
            } else {
              store.update(c);
            }
          }
        }
    """
    store = "public class Store { public void create(String c) { } public void update(String c) { } }"
    root = make_repo(tmp_path / "r", {"src/DefController.java": svc, "src/Store.java": store},
                     {"src/DefController.java": svc, "src/Store.java": store.replace("update(String c) { }",
                                                                                      "update(String c) { c.trim(); }")})
    m = run(root)
    ends = {e["label"]: e for e in box(m, "Store.update")["reach"]["ends"]}
    assert set(ends) == {"POST /defs/copy", "POST /defs/move", "POST /defs/both"}
    assert ends["POST /defs/move"]["sure"] and ends["POST /defs/both"]["sure"]
    copy = ends["POST /defs/copy"]
    assert not copy["sure"] and copy["steps"][0]["branch"]
    assert copy["steps"][0]["why"] == "batch calls update only when isCopy is false, and this call passes true"
    assert "(likely not taken: batch calls update only when isCopy is false, and this call passes true)" in as_text(m)


def test_python_flags_by_keyword_and_negation(tmp_path):
    from prmap import branch
    src = ("def run(items, dry=False):\n    if not dry:\n        apply(items)\n\n\n"
           "def apply(items):\n    return items\n\n\n"
           "def preview():\n    run([], dry=True)\n\n\n"
           "def real():\n    run([])\n\n\n"
           "def changing(dry):\n    dry = not dry\n    if dry:\n        apply([])\n")
    ds = {d.name: d for d in extract("app.py", src.encode())}
    assert branch.blocked(ds["preview"], 11, ds["run"], 3, "apply") == \
        "run calls apply only when dry is false, and this call passes True"
    assert branch.blocked(ds["real"], 15, ds["run"], 3, "apply") is None  # the default is not read
    assert branch.guards(ds["changing"], 21) == [("dry", True)]
    assert branch.blocked(ds["preview"], 11, ds["changing"], 21, "apply") is None  # not its callee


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
    body, legend = text.split("Files named above, by folder:\n")
    assert "  shop/api/: admin.py, routes.py" in legend
    named = [n for line in legend.strip().splitlines() for n in line.split(": ", 1)[1].split(", ")]
    assert named and all(f" {n}:" in body for n in named)
    # A saved map reads back as the same text.
    saved = tmp_path / "map.json"
    saved.write_text(json.dumps(demo_model))
    assert cli.main(["text", str(saved)]) == 0
    assert capsys.readouterr().out == text
    assert cli.main(["text", str(tmp_path / "missing.json")]) == 1


def test_code_that_runs_around_requests_is_an_entry_point_with_its_evidence():
    from prmap.entry import evidence
    src = """
        public class LoginInterceptor implements HandlerInterceptor {
          public boolean preHandle(HttpServletRequest r, HttpServletResponse s, Object h) { return true; }
          public void helper() {}
        }
        public class AuthFilter extends OncePerRequestFilter {
          protected void doFilterInternal(HttpServletRequest a, HttpServletResponse b, FilterChain c) {}
        }
        @Aspect public class LogAspect { @Around("@annotation(OperatorLog)") public Object log(ProceedingJoinPoint p) { return null; } }
        @RestControllerAdvice public class Errors { @ExceptionHandler(ServiceException.class) public Result handle(ServiceException e) { return null; } }
    """
    defs = {d.qual: d for d in extract("Web.java", src.encode())}
    got = {q: entry_of(d) for q, d in defs.items() if d.kind != "module"}
    assert got == {"LoginInterceptor.preHandle": "interceptor: runs before each request it is registered for",
                   "LoginInterceptor.helper": None,
                   "AuthFilter.doFilterInternal": "filter: runs on each request it is registered for",
                   "LogAspect.log": "aspect: runs around the methods matching @annotation(OperatorLog)",
                   "Errors.handle": "exception handler: runs when a controller throws ServiceException"}
    assert evidence(defs["LoginInterceptor.preHandle"]) == ["class LoginInterceptor extends HandlerInterceptor"]
    assert evidence(defs["LogAspect.log"]) == ["@Aspect", '@Around("@annotation(OperatorLog)")']
    py = entries("hooks.py", "@app.before_request\ndef load_user(): pass\n")
    assert py["load_user"] == "runs before each request"


def test_the_text_carries_the_whole_change_outside_tests(demo_model):
    text = as_text(demo_model)
    # Each method's changed lines, under it.
    checkout = text[text.index("CHANGED checkout"):].split("\n\n")[0]
    assert "is itself an entry point: POST /checkout  (@app.post(\"/checkout\"))" in checkout
    assert "    +     if not LIMITER.allow(_client_key(request)):" in checkout
    assert "    -     order = service.create_order(cart, request.coupon)" in checkout
    # Lines outside methods and in files prmap does not read: imports, a module-level object, a YAML file.
    other = text[text.index("OTHER CHANGES"):]
    assert "config/limits.yaml (new file, not read by prmap)" in other and "  +  per_minute: 10" in other
    assert "  +LIMITER = RateLimiter(per_minute=10, burst=3)" in other
    assert "tests/" not in other.split("TESTS touched")[0]  # test files are left out
    # What prmap read, so a reader knows what the callers were searched in.
    assert "To find callers prmap read 14 files at the head commit (12 Python, 2 JavaScript/TypeScript)" in text
    assert '(@app.post("/checkout"))' in text[text.index("ENTRY POINTS"):]  # each route's evidence


def test_an_interceptor_entry_shows_where_it_is_registered(tmp_path):
    web = """
        public class LoginInterceptor implements HandlerInterceptor {
            private final Sessions sessions = new Sessions();
            public boolean preHandle(HttpServletRequest r, HttpServletResponse s, Object h) {
                return sessions.valid(r);
            }
        }
    """
    config = """
        public class AppConfiguration implements WebMvcConfigurer {
            public void addInterceptors(InterceptorRegistry registry) {
                registry.addInterceptor(new LoginInterceptor()).addPathPatterns("/**").excludePathPatterns("/login");
            }
        }
    """
    old = "public class Sessions {\n    public boolean valid(Object r) { return true; }\n}\n"
    files = {"src/main/java/LoginInterceptor.java": web, "src/main/java/AppConfiguration.java": config}
    m = run(make_repo(tmp_path / "w", {**files, "src/main/java/Sessions.java": old},
                      {**files, "src/main/java/Sessions.java": old.replace("return true;", "return r != null;")}))
    text = as_text(m)
    assert "interceptor: runs before each request it is registered for: LoginInterceptor.preHandle" in text
    assert ('registered in AppConfiguration.addInterceptors AppConfiguration.java:2:\n'
            '    registry.addInterceptor(new LoginInterceptor()).addPathPatterns("/**").excludePathPatterns("/login");') in text


def test_a_removed_route_is_named_in_the_map_and_the_text(tmp_path):
    controller = """
        @RestController
        @RequestMapping("cluster")
        public class ClusterController {
            @GetMapping(value = "/list")
            public String list() { return "all"; }
            @GetMapping(value = "/query-by-code")
            public String queryByCode(long code) { return "one"; }
        }
    """
    after = controller.replace('''            @GetMapping(value = "/query-by-code")
            public String queryByCode(long code) { return "one"; }
''', "")
    m = run(make_repo(tmp_path / "c", {"src/main/java/ClusterController.java": controller},
                      {"src/main/java/ClusterController.java": after}))
    gone = box(m, "ClusterController.queryByCode", "deleted")
    assert gone["was_entry"] == "GET /cluster/query-by-code"
    assert gone["was_entry_evidence"] == ['@RequestMapping("cluster")', '@GetMapping(value = "/query-by-code")']
    text = as_text(m)
    assert ('was an entry point, gone with it: GET /cluster/query-by-code  '
            '(@RequestMapping("cluster") @GetMapping(value = "/query-by-code"))') in text


def test_an_inferred_link_says_why_and_a_chain_start_says_what_it_is(tmp_path):
    lib = ("public interface Store { void put(int x); }\n"
           "class DiskStore implements Store { public void put(int x) { } }\n"
           "class CloudStore implements Store { public void put(int x) { } }\n"
           "public class Api { public void save(Store s) { s.put(1); } }\n")
    m = run(make_repo(tmp_path / "s", {"src/main/Lib.java": lib},
                      {"src/main/Lib.java": lib.replace("class DiskStore implements Store { public void put(int x) { } }",
                                                        "class DiskStore implements Store { public void put(int x) { log(); } }")}))
    disk = box(m, "DiskStore.put")
    (caller,) = disk["callers"]
    assert caller["confidence"] == "likely" and caller["why"] == "1 of 2 implementations of Store.put"
    (end,) = disk["reach"]["ends"]
    assert end["label"] is None and end["public"] is True  # Api.save: public, and nothing in the repo calls it
    text = as_text(m)
    assert "(inferred: 1 of 2 implementations of Store.put)" in text
    assert "public API: Api.save" in text
    assert "probably" not in text and "nothing in the repo calls" not in text
