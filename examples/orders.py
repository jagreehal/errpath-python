"""errpath on plain exceptions: no Result, no decorators, nothing to adopt.

See what can be raised:  uv run errpath raises examples/orders.py
See every path:          uv run errpath diagram examples/orders.py handler
"""


class OutOfStock(Exception):
    pass


class CardDeclined(Exception):
    pass


STOCK = {"sku-1": 3}


def reserve(sku: str, quantity: int) -> None:
    if STOCK.get(sku, 0) < quantity:
        raise OutOfStock(sku)
    STOCK[sku] -= quantity


def charge(card: str, amount: int) -> str:
    if card.startswith("0000"):
        raise CardDeclined(card)
    return f"paid {amount}"


def place_order(sku: str, quantity: int, card: str) -> str:
    reserve(sku, quantity)
    return charge(card, quantity * 100)


def handler(event: dict[str, str]) -> tuple[int, str]:
    try:
        return 200, place_order(event["sku"], int(event["quantity"]), event["card"])
    except OutOfStock:
        return 409, "out of stock"


if __name__ == "__main__":
    print(handler({"sku": "sku-1", "quantity": "1", "card": "4242"}))
    print(handler({"sku": "sku-1", "quantity": "9", "card": "4242"}))
