from decimal import Decimal, ROUND_HALF_UP


PLATFORM_FEES = {
    "pix": Decimal("0"),
    "card_1x": Decimal("0.0399"),
}

CENT = Decimal("0.01")


def calculate_fee_rate(payment_method: str, installments: int) -> Decimal:
    method = payment_method.lower()
    if method == "pix":
        return Decimal("0")
    if method == "card":
        if installments == 1:
            return Decimal("0.0399")
        extra = (installments - 1) * Decimal("0.02")
        return Decimal("0.0499") + extra
    raise ValueError(f"Unsupported payment_method: {payment_method}")


def distribute_splits(net_amount: Decimal, splits: list[dict]) -> list[dict]:
    """
    Distribute net_amount among recipients according to percent.
    Uses floor for each entry then adds leftover cents to the first recipient
    (largest remainder method simplified to first-recipient rule).
    """
    results = []
    total_distributed = Decimal("0")

    for i, split in enumerate(splits):
        percent = Decimal(str(split["percent"])) / Decimal("100")
        if i < len(splits) - 1:
            amount = (net_amount * percent).quantize(CENT, rounding=ROUND_HALF_UP)
        else:
            amount = (net_amount - total_distributed).quantize(CENT, rounding=ROUND_HALF_UP)
        total_distributed += amount
        results.append({
            "recipient_id": split["recipient_id"],
            "role": split["role"],
            "amount": amount,
        })

    return results


def calculate_payment(gross_amount: Decimal, payment_method: str, installments: int, splits: list[dict]) -> dict:
    fee_rate = calculate_fee_rate(payment_method, installments)
    platform_fee = (gross_amount * fee_rate).quantize(CENT, rounding=ROUND_HALF_UP)
    net_amount = (gross_amount - platform_fee).quantize(CENT, rounding=ROUND_HALF_UP)
    receivables = distribute_splits(net_amount, splits)
    return {
        "gross_amount": gross_amount,
        "platform_fee_amount": platform_fee,
        "net_amount": net_amount,
        "receivables": receivables,
    }
