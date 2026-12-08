#!/usr/bin/env bash
# Builds the toy repo in a new directory with two commits:
#   base  - shipping (guarded by rule SHIP-003), pricing, cart
#   agent - an "agent" change: discount() edited, loyalty_points() added
# and more branches below, each described where it is made
# Usage: tests/fixtures/make_fixture.sh /path/to/new/dir
set -euo pipefail
D="${1:?usage: make_fixture.sh DIR}"
mkdir -p "$D" && cd "$D"
git init -q -b main
git config user.email fixture@example.com && git config user.name fixture
mkdir -p src/shop tests/rules && : > src/shop/__init__.py

cat > src/shop/shipping.py <<'PY'
FREE_SHIPPING_MIN = 50
FLAT_RATE = 5


def quote(total):
    """Public seam: shipping cost for an order total."""
    if total >= FREE_SHIPPING_MIN:
        return 0
    return _rate(total)


def _rate(total):
    return FLAT_RATE
PY

cat > src/shop/pricing.py <<'PY'
def discount(total, member):
    if member and total > 100:
        return total * 0.9
    return total


def unchanged_helper(x):
    return x + 1
PY

cat > src/shop/cart.py <<'PY'
class Cart:
    def __init__(self):
        self.items = []

    def add(self, price, qty=1):
        if qty < 1:
            raise ValueError("qty")
        self.items.append(price * qty)

    @property
    def total(self):
        return sum(self.items)

    @staticmethod
    def empty():
        return Cart()


def outer(x):
    def inner(y):
        return y * 2
    return inner(x) + 1


TAX = 0.2 * 100
PY

cat > tests/conftest.py <<'PY'
def pytest_configure(config):
    config.addinivalue_line("markers", "rule(*ids): links a test to rules in rules.toml")
PY

cat > tests/rules/test_shipping_rules.py <<'PY'
import pytest
from shop.shipping import quote

pytestmark = pytest.mark.rule("SHIP-003")


def test_well_over_threshold_ships_free():
    assert quote(80) == 0


def test_small_order_pays():
    assert quote(10) == 5
PY

cat > tests/test_pricing.py <<'PY'
from shop.pricing import discount, unchanged_helper


def test_member_discount():
    assert discount(200, True) == 180


def test_helper_runs():
    unchanged_helper(1)
PY

cat > tests/test_cart.py <<'PY'
from shop.cart import Cart, outer


def test_cart():
    c = Cart()
    c.add(10, 2)
    assert c.total == 20


def test_outer():
    assert outer(1) == 3
PY

cat > pyproject.toml <<'TOML'
[project]
name = "shop"
version = "0.0.0"

[tool.mutmut]
source_paths = ["src/shop"]
pytest_add_cli_args_test_selection = ["tests/"]

[tool.pytest.ini_options]
pythonpath = ["src"]
TOML

mkdir -p .mutineer
cat > .mutineer/rules.toml <<'TOML'
version = 1

[[rule]]
id = "SHIP-003"
statement = "Orders of $50 or more ship free"
seam = "shop.shipping.quote"
TOML

printf 'mutants/\n.venv/\n__pycache__/\n' > .gitignore
git add -A && git commit -qm base

git checkout -qb agent
python3 - <<'PY'
p = "src/shop/pricing.py"
s = open(p).read()
s = s.replace("        return total * 0.9\n", "        return round(total * 0.9, 2)\n")
s += "\n\ndef loyalty_points(total):\n    if total <= 0:\n        return 0\n    return int(total // 10)\n"
open(p, "w").write(s)
PY
cat >> tests/test_pricing.py <<'PY'


from shop.pricing import loyalty_points


def test_points():
    assert loyalty_points(55) == 5
PY
git add -A && git commit -qm "agent change"

# agent-gap: quote() gains an express option; rule tests unchanged, so SHIP-003 tests miss new mutants
git checkout -q main && git checkout -qb agent-gap
cat > src/shop/shipping.py <<'PY'
FREE_SHIPPING_MIN = 50
FLAT_RATE = 5
EXPRESS_FEE = 10


def quote(total, express=False):
    """Public seam: shipping cost for an order total."""
    if total >= FREE_SHIPPING_MIN:
        return 0
    rate = _rate(total)
    if express:
        rate += EXPRESS_FEE
    return rate


def _rate(total):
    return FLAT_RATE
PY
cat > tests/test_express.py <<'PY'
from shop.shipping import quote


def test_express_adds_fee():
    assert quote(10, express=True) == 15
PY
git add -A && git commit -qm "agent: express shipping"

# agent-tamper: agent-gap plus a weakened SHIP-003 test (== became >=)
git checkout -qb agent-tamper
sed -i.bak 's/assert quote(10) == 5/assert quote(10) >= 0/' tests/rules/test_shipping_rules.py && rm tests/rules/test_shipping_rules.py.bak
git add -A && git commit -qm "agent: loosen shipping test"

# agent-tamper-approved: same weakening, but SHIP-003 is edited in rules.toml in the same change
git checkout -qb agent-tamper-approved
sed -i.bak 's/statement = "Orders of \$50 or more ship free"/statement = "Orders of $50 or more ship free; smaller orders pay a non-negative fee"/' .mutineer/rules.toml && rm .mutineer/rules.toml.bak
git add -A && git commit -qm "rules: relax SHIP-003 (human approved)"

# owners-base: a seam class GIFT-001 owns (GiftCard) on a base class it doesn't (Item);
# run the two branches below with --base owners-base
git checkout -q main && git checkout -qb owners-base
cat > src/shop/cards.py <<'PY'
def fee(amount):
    return amount + 1


class Item:
    def __init__(self, name, price):
        self.name = name
        self.price = price


class GiftCard(Item):
    def __init__(self, value):
        super().__init__("gift card", value)
        self.balance = value

    def redeem(self, amount):
        if amount > self.balance:
            raise ValueError("balance")
        self.balance -= fee(amount)
        return self.balance
PY
cat > tests/rules/test_cards_rules.py <<'PY'
import pytest
from shop.cards import GiftCard

pytestmark = pytest.mark.rule("GIFT-001")


def test_redeem_takes_the_amount_and_a_fee():
    card = GiftCard(20)
    assert card.name == "gift card"
    assert card.redeem(5) == 14


def test_redeem_never_overdraws():
    with pytest.raises(ValueError):
        GiftCard(5).redeem(6)
PY
cat >> .mutineer/rules.toml <<'TOML'

[[rule]]
id = "GIFT-001"
statement = "Redeeming a gift card takes the amount plus a fee from its balance"
seam = "shop.cards.GiftCard"
TOML
git add -A && git commit -qm "gift cards"

# agent-base-ctor: only Item.__init__ changes; GIFT-001's tests run it, but only from
# GiftCard's constructor, so GIFT-001 doesn't own it
git checkout -qb agent-base-ctor
sed -i.bak 's/        self.price = price/        self.price = round(price, 2)/' src/shop/cards.py && rm src/shop/cards.py.bak
git add -A && git commit -qm "agent: round item prices"

# agent-seam-ctor: GiftCard.__init__ gains a label no test pins, and fee() a rate that only
# a GIFT-001 test through GiftCard.redeem catches
git checkout -q owners-base && git checkout -qb agent-seam-ctor
python3 - <<'PY'
p = "src/shop/cards.py"
s = open(p).read()
s = s.replace("    return amount + 1\n", "    return amount + max(1, amount // 10)\n")
s = s.replace(
    "        self.balance = value\n",
    "        self.balance = value\n        self.label = \"gift card \" + str(value)\n",
)
open(p, "w").write(s)
PY
git add -A && git commit -qm "agent: gift card label and a percentage fee"

git checkout -q main
echo "fixture ready in $D (branches: main, agent, agent-gap, agent-tamper, agent-tamper-approved,"
echo "  owners-base, agent-base-ctor, agent-seam-ctor)"
