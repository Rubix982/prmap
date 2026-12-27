// The demo pull request's diff (git diff main rate-limit-checkout), with the lines of add_item it leaves out marked "hid".
window.DIFF = [
[
"file",
"README.md"
],
[
"gap",
"@@ -1,3 +1,5 @@"
],
[
"ctx",
" # shop"
],
[
"ctx",
" "
],
[
"ctx",
" A toy shop backend."
],
[
"add",
"+"
],
[
"add",
"+Checkout is rate limited per client (see `shop/services/limits.py`)."
],
[
"file",
"config/limits.yaml"
],
[
"gap",
"@@ -0,0 +1,3 @@"
],
[
"add",
"+checkout:"
],
[
"add",
"+  per_minute: 10"
],
[
"add",
"+  burst: 3"
],
[
"file",
"shop/api/routes.py"
],
[
"gap",
"@@ -1,7 +1,10 @@"
],
[
"ctx",
" from shop.web import app"
],
[
"ctx",
" from shop.services.orders import OrderService"
],
[
"add",
"+from shop.services.limits import RateLimiter"
],
[
"ctx",
" from shop.db.models import Cart"
],
[
"ctx",
" "
],
[
"add",
"+LIMITER = RateLimiter(per_minute=10, burst=3)"
],
[
"add",
"+"
],
[
"ctx",
" "
],
[
"ctx",
" @app.get(\"/cart\")"
],
[
"ctx",
" def get_cart(request):"
],
[
"gap",
"@@ -17,9 +20,15 @@ def add_item(request, sku, qty=1):"
],
[
"hid",
" @app.post(\"/cart/items\")"
],
[
"hid",
" def add_item(request, sku, qty=1):"
],
[
"hid",
"     cart = Cart.load(request.user_id)"
],
[
"hid",
"     cart.add_line(sku, qty)"
],
[
"hid",
"     cart.save()"
],
[
"ctx",
"     return cart.to_dict()"
],
[
"ctx",
" "
],
[
"ctx",
" "
],
[
"add",
"+def _client_key(request):"
],
[
"add",
"+    return request.headers.get(\"X-Client-Id\") or request.remote_addr"
],
[
"add",
"+"
],
[
"add",
"+"
],
[
"ctx",
" @app.post(\"/checkout\")"
],
[
"ctx",
" def checkout(request):"
],
[
"add",
"+    if not LIMITER.allow(_client_key(request)):"
],
[
"add",
"+        return {\"error\": \"too many checkouts, try again in a minute\"}, 429"
],
[
"ctx",
"     cart = Cart.load(request.user_id)"
],
[
"ctx",
"     service = OrderService()"
],
[
"del",
"-    order = service.create_order(cart, request.coupon)"
],
[
"add",
"+    order = service.create_order(cart, request.coupon, idempotency_key=request.headers.get(\"Idempotency-Key\"))"
],
[
"ctx",
"     return {\"order\": order.to_dict()}"
],
[
"file",
"shop/db/models.py"
],
[
"gap",
"@@ -16,8 +16,8 @@ class Cart:"
],
[
"ctx",
"     def load(cls, user_id):"
],
[
"ctx",
"         return cls()"
],
[
"ctx",
" "
],
[
"del",
"-    def add_line(self, sku, qty):"
],
[
"del",
"-        pass"
],
[
"add",
"+    def add_line(self, sku, qty, price):"
],
[
"add",
"+        self.lines.append((sku, qty, price))"
],
[
"ctx",
" "
],
[
"ctx",
"     def save(self):"
],
[
"ctx",
"         pass"
],
[
"file",
"shop/db/queries.py"
],
[
"gap",
"@@ -5,6 +5,5 @@ def find_order(order_id):"
],
[
"ctx",
"     return Order(None, 0)"
],
[
"ctx",
" "
],
[
"ctx",
" "
],
[
"del",
"-def legacy_lookup(user_id):"
],
[
"del",
"-    \"\"\"Old reporting path.\"\"\""
],
[
"del",
"-    return [find_order(i) for i in range(3)]"
],
[
"add",
"+def find_by_idempotency_key(key):"
],
[
"add",
"+    return None"
],
[
"file",
"shop/services/limits.py"
],
[
"gap",
"@@ -0,0 +1,23 @@"
],
[
"add",
"+import time"
],
[
"add",
"+"
],
[
"add",
"+"
],
[
"add",
"+class RateLimiter:"
],
[
"add",
"+    \"\"\"Token bucket per client key.\"\"\""
],
[
"add",
"+"
],
[
"add",
"+    def __init__(self, per_minute, burst):"
],
[
"add",
"+        self.rate = per_minute / 60.0"
],
[
"add",
"+        self.burst = burst"
],
[
"add",
"+        self.buckets = {}"
],
[
"add",
"+"
],
[
"add",
"+    def allow(self, key):"
],
[
"add",
"+        tokens, last = self._refill(key)"
],
[
"add",
"+        if tokens < 1:"
],
[
"add",
"+            return False"
],
[
"add",
"+        self.buckets[key] = (tokens - 1, last)"
],
[
"add",
"+        return True"
],
[
"add",
"+"
],
[
"add",
"+    def _refill(self, key):"
],
[
"add",
"+        now = time.monotonic()"
],
[
"add",
"+        tokens, last = self.buckets.get(key, (self.burst, now))"
],
[
"add",
"+        tokens = min(self.burst, tokens + (now - last) * self.rate)"
],
[
"add",
"+        return tokens, now"
],
[
"file",
"shop/services/orders.py"
],
[
"gap",
"@@ -1,14 +1,18 @@"
],
[
"ctx",
" from shop.db.models import Order"
],
[
"del",
"-from shop.db.queries import find_order"
],
[
"del",
"-from shop.services.pricing import apply_discount, compute_tax"
],
[
"del",
"-from shop.utils.money import round_cents"
],
[
"add",
"+from shop.db.queries import find_order, find_by_idempotency_key"
],
[
"add",
"+from shop.services.pricing import apply_discount, tax_for, round_cents"
],
[
"ctx",
" "
],
[
"ctx",
" "
],
[
"ctx",
" class OrderService:"
],
[
"del",
"-    def create_order(self, cart, coupon):"
],
[
"add",
"+    def create_order(self, cart, coupon, idempotency_key=None):"
],
[
"add",
"+        if idempotency_key:"
],
[
"add",
"+            existing = find_by_idempotency_key(idempotency_key)"
],
[
"add",
"+            if existing:"
],
[
"add",
"+                return existing"
],
[
"ctx",
"         subtotal = self._total(cart)"
],
[
"ctx",
"         subtotal = apply_discount(subtotal, coupon)"
],
[
"del",
"-        order = Order(cart.user_id, subtotal + compute_tax(subtotal, cart.region))"
],
[
"add",
"+        order = Order(cart.user_id, subtotal + tax_for(subtotal, cart.region))"
],
[
"add",
"+        order.idempotency_key = idempotency_key"
],
[
"ctx",
"         order.save()"
],
[
"ctx",
"         return order"
],
[
"ctx",
" "
],
[
"gap",
"@@ -19,4 +23,5 @@ class OrderService:"
],
[
"ctx",
"         return order"
],
[
"ctx",
" "
],
[
"ctx",
"     def _total(self, cart):"
],
[
"del",
"-        return round_cents(sum(line.price * line.qty for line in cart.lines))"
],
[
"add",
"+        lines = [line for line in cart.lines if line.qty > 0]"
],
[
"add",
"+        return round_cents(sum(line.price * line.qty for line in lines))"
],
[
"file",
"shop/services/pricing.py"
],
[
"gap",
"@@ -1,12 +1,16 @@"
],
[
"ctx",
" RATES = {\"US\": 0.07, \"EU\": 0.2}"
],
[
"ctx",
" "
],
[
"ctx",
" "
],
[
"add",
"+def round_cents(amount):"
],
[
"add",
"+    return round(amount, 2)"
],
[
"add",
"+"
],
[
"add",
"+"
],
[
"ctx",
" def apply_discount(amount, coupon):"
],
[
"del",
"-    if coupon is None:"
],
[
"add",
"+    if coupon is None or coupon.expired:"
],
[
"ctx",
"         return amount"
],
[
"del",
"-    return amount * (1 - coupon.percent / 100)"
],
[
"add",
"+    return max(0, amount * (1 - coupon.percent / 100))"
],
[
"ctx",
" "
],
[
"ctx",
" "
],
[
"del",
"-def compute_tax(amount, region):"
],
[
"add",
"+def tax_for(amount, region):"
],
[
"ctx",
"     rate = RATES.get(region, 0.0)"
],
[
"ctx",
"     return amount * rate"
],
[
"file",
"shop/utils/money.py"
],
[
"gap",
"@@ -1,5 +1,4 @@"
],
[
"del",
"-def round_cents(amount):"
],
[
"del",
"-    return round(amount, 2)"
],
[
"add",
"+from shop.services.pricing import round_cents"
],
[
"ctx",
" "
],
[
"ctx",
" "
],
[
"ctx",
" def format_price(amount, currency=\"USD\"):"
],
[
"file",
"tests/test_limits.py"
],
[
"gap",
"@@ -0,0 +1,7 @@"
],
[
"add",
"+from shop.services.limits import RateLimiter"
],
[
"add",
"+"
],
[
"add",
"+"
],
[
"add",
"+def test_burst_then_block():"
],
[
"add",
"+    limiter = RateLimiter(per_minute=1, burst=2)"
],
[
"add",
"+    assert limiter.allow(\"a\") and limiter.allow(\"a\")"
],
[
"add",
"+    assert not limiter.allow(\"a\")"
],
[
"file",
"tests/test_orders.py"
],
[
"gap",
"@@ -6,6 +6,12 @@ def test_create_order(cart):"
],
[
"ctx",
"     assert order.total > 0"
],
[
"ctx",
" "
],
[
"ctx",
" "
],
[
"add",
"+def test_create_order_is_idempotent(cart):"
],
[
"add",
"+    first = OrderService().create_order(cart, None, idempotency_key=\"k1\")"
],
[
"add",
"+    second = OrderService().create_order(cart, None, idempotency_key=\"k1\")"
],
[
"add",
"+    assert first is second"
],
[
"add",
"+"
],
[
"add",
"+"
],
[
"ctx",
" def test_cancel(order_id):"
],
[
"ctx",
"     order = OrderService().cancel_order(order_id, reason=\"test\")"
],
[
"ctx",
"     assert order.status == \"cancelled\""
],
[
"file",
"web/CartView.tsx"
],
[
"gap",
"@@ -1,10 +1,14 @@"
],
[
"ctx",
" import { formatPrice } from \"./format\";"
],
[
"ctx",
" "
],
[
"add",
"+function LineItem({ line }: { line: Line }) {"
],
[
"add",
"+  return <li>{line.name} {formatPrice(line.price * line.qty, line.currency)}</li>;"
],
[
"add",
"+}"
],
[
"add",
"+"
],
[
"ctx",
" export function CartView({ cart }: { cart: Cart }) {"
],
[
"ctx",
"   return ("
],
[
"ctx",
"     <ul>"
],
[
"ctx",
"       {cart.lines.map((l) => ("
],
[
"del",
"-        <li key={l.sku}>{l.name} {formatPrice(l.price * l.qty)}</li>"
],
[
"add",
"+        <LineItem key={l.sku} line={l} />"
],
[
"ctx",
"       ))}"
],
[
"ctx",
"     </ul>"
],
[
"ctx",
"   );"
],
[
"file",
"web/format.ts"
],
[
"gap",
"@@ -1,3 +1,4 @@"
],
[
"del",
"-export function formatPrice(amount: number): string {"
],
[
"del",
"-  return \"$\" + amount.toFixed(2);"
],
[
"add",
"+export function formatPrice(amount: number, currency = \"USD\"): string {"
],
[
"add",
"+  const symbol = currency === \"EUR\" ? \"€\" : \"$\";"
],
[
"add",
"+  return symbol + amount.toFixed(2);"
],
[
"ctx",
" }"
]
];
