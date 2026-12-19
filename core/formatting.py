from decimal import Decimal, InvalidOperation


def format_inr(value):
    # 1234567.5 -> "₹12,34,567.50"; whole rupees drop the ".00".
    if value is None:
        return "—"
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return "—"
    sign = "-" if amount < 0 else ""
    whole, paise = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return f"{sign}₹{whole}" + ("" if paise == "00" else "." + paise)


def format_inr_short(value):
    # 12500 -> "₹12.5K", 250000 -> "₹2.5L", 30000000 -> "₹3Cr". For tight spaces only.
    if value is None:
        return "—"
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "—"
    sign = "-" if amount < 0 else ""
    amount = abs(amount)
    for limit, suffix in ((Decimal("10000000"), "Cr"), (Decimal("100000"), "L"), (Decimal("1000"), "K")):
        if amount >= limit:
            text = f"{(amount / limit).quantize(Decimal('0.1'))}".rstrip("0").rstrip(".")
            return f"{sign}₹{text}{suffix}"
    return f"{sign}₹{amount.quantize(Decimal('1'))}"
