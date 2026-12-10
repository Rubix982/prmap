"""Build a small demo repo with a `main` branch and a `rate-limit-checkout` feature branch.

    python examples/make_demo.py /path/to/demo-shop
    cd /path/to/demo-shop && prmap --base main --head rate-limit-checkout
"""

import subprocess
import sys
import textwrap
from pathlib import Path

BASE = {
    "README.md": "# shop\n\nA toy shop backend.\n",
    "shop/web.py": '''
        from flask import Flask

        app = Flask(__name__)
    ''',
    "shop/api/routes.py": '''
        from shop.web import app
        from shop.services.orders import OrderService
        from shop.db.models import Cart


        @app.get("/cart")
        def get_cart(request):
            cart = Cart.load(request.user_id)
            return cart.to_dict()


        @app.post("/cart/items")
        def add_item(request, sku, qty=1):
            cart = Cart.load(request.user_id)
            cart.add_line(sku, qty)
            cart.save()
            return cart.to_dict()


        @app.post("/checkout")
        def checkout(request):
            cart = Cart.load(request.user_id)
            service = OrderService()
            order = service.create_order(cart, request.coupon)
            return {"order": order.to_dict()}
    ''',
    "shop/api/admin.py": '''
        from shop.web import app
        from shop.services.orders import OrderService


        @app.post("/admin/orders/<order_id>/refund")
        def refund(request, order_id):
            service = OrderService()
            return service.cancel_order(order_id, reason="refund")


        @app.post("/admin/carts/import")
        def bulk_import(request, carts):
            service = OrderService()
            return [service.create_order(c, None) for c in carts]
    ''',
    "shop/services/orders.py": '''
        from shop.db.models import Order
        from shop.db.queries import find_order
        from shop.services.pricing import apply_discount, compute_tax
        from shop.utils.money import round_cents


        class OrderService:
            def create_order(self, cart, coupon):
                subtotal = self._total(cart)
                subtotal = apply_discount(subtotal, coupon)
                order = Order(cart.user_id, subtotal + compute_tax(subtotal, cart.region))
                order.save()
                return order

            def cancel_order(self, order_id, reason):
                order = find_order(order_id)
                order.status = "cancelled"
                order.save()
                return order

            def _total(self, cart):
                return round_cents(sum(line.price * line.qty for line in cart.lines))
    ''',
    "shop/services/pricing.py": '''
        RATES = {"US": 0.07, "EU": 0.2}


        def apply_discount(amount, coupon):
            if coupon is None:
                return amount
            return amount * (1 - coupon.percent / 100)


        def compute_tax(amount, region):
            rate = RATES.get(region, 0.0)
            return amount * rate
    ''',
    "shop/db/models.py": '''
        class Order:
            def __init__(self, user_id, total):
                self.user_id = user_id
                self.total = total
                self.status = "open"

            def save(self):
                pass

            def to_dict(self):
                return {"user": self.user_id, "total": self.total, "status": self.status}


        class Cart:
            @classmethod
            def load(cls, user_id):
                return cls()

            def add_line(self, sku, qty):
                pass

            def save(self):
                pass

            def to_dict(self):
                return {}
    ''',
    "shop/db/queries.py": '''
        from shop.db.models import Order


        def find_order(order_id):
            return Order(None, 0)


        def legacy_lookup(user_id):
            """Old reporting path."""
            return [find_order(i) for i in range(3)]
    ''',
    "shop/utils/money.py": '''
        def round_cents(amount):
            return round(amount, 2)


        def format_price(amount, currency="USD"):
            return f"{currency} {round_cents(amount):.2f}"
    ''',
    "shop/cli/report.py": '''
        from shop.db.queries import legacy_lookup
        from shop.utils.money import format_price


        def daily_report(user_id):
            orders = legacy_lookup(user_id)
            return "\\n".join(format_price(o.total) for o in orders)
    ''',
    "tests/test_orders.py": '''
        from shop.services.orders import OrderService


        def test_create_order(cart):
            order = OrderService().create_order(cart, None)
            assert order.total > 0


        def test_cancel(order_id):
            order = OrderService().cancel_order(order_id, reason="test")
            assert order.status == "cancelled"
    ''',
    "web/format.ts": '''
        export function formatPrice(amount: number): string {
          return "$" + amount.toFixed(2);
        }
    ''',
    "web/CartView.tsx": '''
        import { formatPrice } from "./format";

        export function CartView({ cart }: { cart: Cart }) {
          return (
            <ul>
              {cart.lines.map((l) => (
                <li key={l.sku}>{l.name} {formatPrice(l.price * l.qty)}</li>
              ))}
            </ul>
          );
        }
    ''',
}

HEAD = {
    "README.md": "# shop\n\nA toy shop backend.\n\nCheckout is rate limited per client (see `shop/services/limits.py`).\n",
    "config/limits.yaml": "checkout:\n  per_minute: 10\n  burst: 3\n",
    "shop/web.py": BASE["shop/web.py"],
    "shop/api/routes.py": '''
        from shop.web import app
        from shop.services.orders import OrderService
        from shop.services.limits import RateLimiter
        from shop.db.models import Cart

        LIMITER = RateLimiter(per_minute=10, burst=3)


        @app.get("/cart")
        def get_cart(request):
            cart = Cart.load(request.user_id)
            return cart.to_dict()


        @app.post("/cart/items")
        def add_item(request, sku, qty=1):
            cart = Cart.load(request.user_id)
            cart.add_line(sku, qty)
            cart.save()
            return cart.to_dict()


        def _client_key(request):
            return request.headers.get("X-Client-Id") or request.remote_addr


        @app.post("/checkout")
        def checkout(request):
            if not LIMITER.allow(_client_key(request)):
                return {"error": "too many checkouts, try again in a minute"}, 429
            cart = Cart.load(request.user_id)
            service = OrderService()
            order = service.create_order(cart, request.coupon, idempotency_key=request.headers.get("Idempotency-Key"))
            return {"order": order.to_dict()}
    ''',
    "shop/api/admin.py": BASE["shop/api/admin.py"],
    "shop/services/limits.py": '''
        import time


        class RateLimiter:
            """Token bucket per client key."""

            def __init__(self, per_minute, burst):
                self.rate = per_minute / 60.0
                self.burst = burst
                self.buckets = {}

            def allow(self, key):
                tokens, last = self._refill(key)
                if tokens < 1:
                    return False
                self.buckets[key] = (tokens - 1, last)
                return True

            def _refill(self, key):
                now = time.monotonic()
                tokens, last = self.buckets.get(key, (self.burst, now))
                tokens = min(self.burst, tokens + (now - last) * self.rate)
                return tokens, now
    ''',
    "shop/services/orders.py": '''
        from shop.db.models import Order
        from shop.db.queries import find_order, find_by_idempotency_key
        from shop.services.pricing import apply_discount, tax_for, round_cents


        class OrderService:
            def create_order(self, cart, coupon, idempotency_key=None):
                if idempotency_key:
                    existing = find_by_idempotency_key(idempotency_key)
                    if existing:
                        return existing
                subtotal = self._total(cart)
                subtotal = apply_discount(subtotal, coupon)
                order = Order(cart.user_id, subtotal + tax_for(subtotal, cart.region))
                order.idempotency_key = idempotency_key
                order.save()
                return order

            def cancel_order(self, order_id, reason):
                order = find_order(order_id)
                order.status = "cancelled"
                order.save()
                return order

            def _total(self, cart):
                lines = [line for line in cart.lines if line.qty > 0]
                return round_cents(sum(line.price * line.qty for line in lines))
    ''',
    "shop/services/pricing.py": '''
        RATES = {"US": 0.07, "EU": 0.2}


        def round_cents(amount):
            return round(amount, 2)


        def apply_discount(amount, coupon):
            if coupon is None or coupon.expired:
                return amount
            return max(0, amount * (1 - coupon.percent / 100))


        def tax_for(amount, region):
            rate = RATES.get(region, 0.0)
            return amount * rate
    ''',
    "shop/db/models.py": BASE["shop/db/models.py"].replace(
        "def add_line(self, sku, qty):\n                pass",
        "def add_line(self, sku, qty, price):\n                self.lines.append((sku, qty, price))"),
    "shop/db/queries.py": '''
        from shop.db.models import Order


        def find_order(order_id):
            return Order(None, 0)


        def find_by_idempotency_key(key):
            return None
    ''',
    "shop/utils/money.py": '''
        from shop.services.pricing import round_cents


        def format_price(amount, currency="USD"):
            return f"{currency} {round_cents(amount):.2f}"
    ''',
    "shop/cli/report.py": BASE["shop/cli/report.py"],
    "tests/test_orders.py": '''
        from shop.services.orders import OrderService


        def test_create_order(cart):
            order = OrderService().create_order(cart, None)
            assert order.total > 0


        def test_create_order_is_idempotent(cart):
            first = OrderService().create_order(cart, None, idempotency_key="k1")
            second = OrderService().create_order(cart, None, idempotency_key="k1")
            assert first is second


        def test_cancel(order_id):
            order = OrderService().cancel_order(order_id, reason="test")
            assert order.status == "cancelled"
    ''',
    "tests/test_limits.py": '''
        from shop.services.limits import RateLimiter


        def test_burst_then_block():
            limiter = RateLimiter(per_minute=1, burst=2)
            assert limiter.allow("a") and limiter.allow("a")
            assert not limiter.allow("a")
    ''',
    "web/format.ts": '''
        export function formatPrice(amount: number, currency = "USD"): string {
          const symbol = currency === "EUR" ? "€" : "$";
          return symbol + amount.toFixed(2);
        }
    ''',
    "web/CartView.tsx": '''
        import { formatPrice } from "./format";

        function LineItem({ line }: { line: Line }) {
          return <li>{line.name} {formatPrice(line.price * line.qty, line.currency)}</li>;
        }

        export function CartView({ cart }: { cart: Cart }) {
          return (
            <ul>
              {cart.lines.map((l) => (
                <LineItem key={l.sku} line={l} />
              ))}
            </ul>
          );
        }
    ''',
}


def write(root: Path, files: dict):
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        text = textwrap.dedent(body).lstrip("\n")
        p.write_text(text)
    # Remove files that are not in this snapshot.
    for p in root.rglob("*"):
        if p.is_file() and ".git" not in p.parts and str(p.relative_to(root)) not in files:
            p.unlink()


def git(root: Path, *args):
    subprocess.run(["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.com", *args],
                   cwd=root, check=True, capture_output=True)


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "demo-shop").resolve()
    if root.exists() and any(root.iterdir()):
        sys.exit(f"{root} exists and is not empty")
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    write(root, BASE)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Shop backend")
    git(root, "checkout", "-q", "-b", "rate-limit-checkout")
    write(root, HEAD)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Rate limit checkout and make order creation idempotent")
    git(root, "checkout", "-q", "main")
    print(f"Demo repo at {root}\n  cd {root} && prmap --base main --head rate-limit-checkout")


if __name__ == "__main__":
    main()
