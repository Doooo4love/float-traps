"""A checkout that looks fine and charges the wrong cent.

Every line here runs. Several of them quietly produce a number
that is not the number written in the source. This is the file
float-traps is pointed at in the README; it is deliberately
trap-laden, not code to copy.
"""

import json
import math
from decimal import Decimal


def checkout(cart, tax_rate=0.07):
    price = 19.99
    total = float(cart["total"])
    balance = Decimal(19.99)

    subtotal = sum(item.price for item in cart["items"])
    discount = subtotal * 0.15
    total += 0.1
    total = round(total, 2)
    print(round(total, 2))

    if total == 59.97:
        print("matches the invoice")
    if 0.1 + 0.2 == 0.3:
        print("never printed")
    assert total == 59.97

    cents = int(price * 100)
    whole_dollars = int(price)
    parsed = int("19.99")
    rounded = round(2.675, 2)
    floored = math.floor(price)
    split = price // 3

    if total == float("nan"):
        print("never printed either")
    if total != total:
        print("the hand-rolled NaN test")
    if abs(total - subtotal) < 1e-9:
        print("close enough, at this scale")

    payload = {"price": 19.99, "total": total, "currency": "USD"}
    lookup = {0.1: "dime", 0.3: "thirty cents"}
    steps = [round(step, 2) for step in range(3)]
    ordered = sorted(cart["items"], key=lambda item: float(item.price))

    message = f"Your total is {total}"
    receipt = f"Your total is {total:.2f}"
    return json.dumps(payload), cents, message, receipt
