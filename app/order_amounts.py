from decimal import Decimal, InvalidOperation


def won_amount(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("금액이 올바르지 않습니다.")
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("금액이 올바르지 않습니다.") from None
    if (
        not amount.is_finite()
        or amount < 0
        or amount != amount.to_integral_value()
        or amount > 9007199254740991
    ):
        raise ValueError("금액이 올바르지 않습니다.")
    return amount


def order_amounts(order, items):
    if not items:
        return None
    try:
        subtotal = Decimal(0)
        for item in items:
            quantity = item.get("quantity")
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
                return None
            subtotal += won_amount(item.get("price")) * quantity
        subtotal = won_amount(subtotal)
        shipping = won_amount(order.get("shipping_fee"))
        stored = won_amount(order.get("total_amount"))
        total = won_amount(subtotal + shipping)
    except ValueError:
        return None
    if stored not in (subtotal, total):
        return None
    return int(subtotal), int(shipping), int(total)
