"""What prmap reports for the demo PR, which plants one example of each case it should catch."""

from conftest import box, make_repo


def test_counts(demo_model):
    s = demo_model["summary"]
    assert (s["added"], s["modified"], s["deleted"]) == (6, 9, 1)
    assert s["tests"] == {"added": 2, "modified": 0, "deleted": 0}
    assert s["outside_callers"] == 6


def test_removed_but_still_called(demo_model):
    b = box(demo_model, "legacy_lookup", "deleted")
    assert [c["name"] for c in b["callers"]] == ["daily_report"]
    assert b["callers"][0]["confidence"] == "sure"
    hint = [h for h in demo_model["hints"] if h["box"] == b["id"]]
    assert hint and hint[0]["level"] == "danger"


def test_signature_change_with_untouched_callers(demo_model):
    b = box(demo_model, "OrderService.create_order")
    assert b["sig_changed"]
    assert b["old_sig"] == "create_order(self, cart, coupon)"
    assert b["sig"] == "create_order(self, cart, coupon, idempotency_key=None)"
    untouched = sorted(c["name"] for c in b["callers"] if not c["touched"])
    assert untouched == ["bulk_import", "test_create_order"]
    # The new parameter is optional, so the untouched callers still fit the new signature.
    assert all(c["fit"] == "ok" for c in b["callers"])
    hint = next(h for h in demo_model["hints"] if h["box"] == b["id"])
    assert hint["level"] == "info" and "still fit" in hint["text"]


def test_rename_and_move_are_one_changed_box(demo_model):
    assert box(demo_model, "tax_for")["note"] == "Renamed from compute_tax"
    assert box(demo_model, "round_cents")["note"] == "Moved from shop/utils/money.py"
    names = {b["qual"] for b in demo_model["boxes"] if b["status"] in ("added", "deleted")}
    assert not names & {"compute_tax", "tax_for", "round_cents"}


def test_calls_gained_and_lost(demo_model):
    b = box(demo_model, "OrderService.create_order")
    new_calls = {c["name"] for c in b["callees"] if c["new"]}
    assert {"find_by_idempotency_key", "tax_for"} <= new_calls
    assert b["lost_calls"] == ["compute_tax"]


def test_jsx_element_counts_as_a_call(demo_model):
    line_item = box(demo_model, "LineItem", "added")
    assert [c["name"] for c in line_item["callers"]] == ["CartView"]
    assert box(demo_model, "CartView")["lost_calls"] == ["formatPrice"]


def test_a_module_variable_types_its_calls(demo_model):
    # LIMITER = RateLimiter(...) at the top of routes.py; checkout() calls LIMITER.allow(...).
    allow = box(demo_model, "RateLimiter.allow")
    assert ("checkout", "sure") in {(c["name"], c["confidence"]) for c in allow["callers"]}


def test_top_level_code_is_a_caller(demo_model):
    init = box(demo_model, "RateLimiter.__init__")
    assert ("(top level)", "shop/api/routes.py") in {(c["name"], c["path"]) for c in init["callers"]}


def test_files_without_method_changes_are_listed(demo_model):
    assert {f["path"] for f in demo_model["off_map"]} == {"README.md", "config/limits.yaml"}


def test_columns_run_from_callers_to_callees(demo_model):
    rank = {c["name"]: c["rank"] for c in demo_model["components"]}
    assert rank["shop/api"] < rank["shop/services"] < rank["shop/db"]


def test_every_edge_joins_two_boxes_on_the_map(demo_model):
    ids = {b["id"] for b in demo_model["boxes"]}
    for e in demo_model["edges"]:
        assert e["from"] in ids and e["to"] in ids and e["from"] != e["to"]


def test_a_caller_left_behind_by_a_new_required_parameter(demo_model):
    b = box(demo_model, "Cart.add_line")
    assert b["sig_changed"]
    (c,) = b["callers"]
    assert (c["name"], c["touched"], c["fit"], c["fit_reason"]) == ("add_item", False, "breaks", "leaves out price")
    assert c["confidence"] == "sure"  # cart = Cart.load(...), and load is a classmethod returning cls()
    assert any(h["box"] == b["id"] and h["level"] == "danger" for h in demo_model["hints"])


def test_changed_files_are_carried_whole_with_each_methods_place_in_them(demo_model):
    b = box(demo_model, "OrderService.create_order")
    a = b["around"]
    src = demo_model["sources"][a["src"]]
    assert a["src"] == "head:shop/services/orders.py" and a["new_side"]
    assert src["lines"][a["start"] - 1].strip().startswith("def create_order")
    assert src["lines"][a["start"] - 2].strip() == "class OrderService:"
    assert len(src["spans"]) == len(src["lines"])
    # The old version reads the same for a while around the method: those lines keep both numbers.
    assert a["other_start"] == 8 and a["match_above"] >= 1 and a["match_below"] >= 1
    assert b["before"] == [] and b["after"] == []  # carried whole, so no windows
    # A removed method is shown in the old file.
    gone = box(demo_model, "legacy_lookup", "deleted")
    assert gone["around"]["src"].startswith("base:") and not gone["around"]["new_side"]


def test_files_past_the_budget_fall_back_to_thirty_lines(tmp_path, monkeypatch):
    from prmap import analyze as an
    monkeypatch.setattr(an, "FULL_FILES_BUDGET", 0)
    body = "".join(f"x{i} = {i}\n" for i in range(60))
    repo = make_repo(tmp_path / "r", {"a.py": body + "def f():\n    return 1\n" + body},
                     {"a.py": body + "def f():\n    return 2\n" + body})
    m = an.analyze(repo, "main", "feature", {"title": "t", "pr": None, "url": None, "author": None, "slug": None,
                                             "base_label": "main", "head_label": "feature", "repo_name": "r"})
    f = box(m, "f")
    assert m["sources"] == {} and f["around"] is None
    assert len(f["before"]) == 30 and len(f["after"]) == 30
    assert f["before"][-1][1:4] == [60, 60, "x59 = 59"]
