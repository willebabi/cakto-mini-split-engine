from decimal import Decimal
from rest_framework import serializers


class SplitSerializer(serializers.Serializer):
    recipient_id = serializers.CharField(max_length=255)
    role = serializers.CharField(max_length=50)
    percent = serializers.DecimalField(max_digits=5, decimal_places=2)

    def validate_percent(self, value):
        if value <= 0 or value > 100:
            raise serializers.ValidationError("percent must be > 0 and <= 100.")
        return value


class PaymentInputSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    currency = serializers.CharField(max_length=3)
    payment_method = serializers.CharField(max_length=10)
    installments = serializers.IntegerField(default=1, required=False)
    splits = SplitSerializer(many=True)

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("amount must be > 0.")
        return value

    def validate_currency(self, value):
        if value.upper() != "BRL":
            raise serializers.ValidationError("Only BRL is supported.")
        return value.upper()

    def validate(self, data):
        method = data["payment_method"].lower()
        installments = data.get("installments", 1)
        splits = data.get("splits", [])

        if method not in ("pix", "card"):
            raise serializers.ValidationError({"payment_method": "Must be 'pix' or 'card'."})

        if method == "pix":
            if installments and installments != 1:
                raise serializers.ValidationError({"installments": "PIX does not support installments."})
            data["installments"] = 1

        if method == "card":
            if not (1 <= installments <= 12):
                raise serializers.ValidationError({"installments": "CARD installments must be between 1 and 12."})

        if not (1 <= len(splits) <= 5):
            raise serializers.ValidationError({"splits": "Must have 1 to 5 recipients."})

        total_percent = sum(Decimal(str(s["percent"])) for s in splits)
        if total_percent != Decimal("100"):
            raise serializers.ValidationError({"splits": f"Percentages must sum to 100, got {total_percent}."})

        return data
