"""Checkout railway — mirror of the Rust errpath place_order example."""

from __future__ import annotations

from errpath import Ok, Result, safe


class Cart:
    def __init__(self, has_coupon: bool = False) -> None:
        self.has_coupon = has_coupon


class Card:
    pass


class Receipt:
    pass


class PriceError(Exception):
    pass


class CouponError(Exception):
    pass


class CardDeclined(Exception):
    pass


class DbError(Exception):
    pass


class EmailError(Exception):
    pass


class OrderError(Exception):
    pass


def price(_cart: Cart) -> Result[int, PriceError]:
    return Ok(10)


def validate_coupon(_cart: Cart) -> Result[None, CouponError]:
    return Ok(None)


def charge(_card: Card, _total: int) -> Result[Receipt, CardDeclined]:
    return Ok(Receipt())


def save_order(_cart: Cart, _payment: Receipt) -> Result[Receipt, DbError]:
    return Ok(Receipt())


def send_confirmation(_receipt: Receipt) -> Result[None, EmailError]:
    return Ok(None)


@safe
def place_order(cart: Cart, card: Card) -> Receipt:
    total = price(cart).unwrap()
    if cart.has_coupon:
        validate_coupon(cart).unwrap()
    payment = charge(card, total).unwrap()
    receipt = save_order(cart, payment).unwrap()
    send_confirmation(receipt).unwrap()
    return receipt
