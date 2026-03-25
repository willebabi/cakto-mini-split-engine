import hashlib
import json
from decimal import Decimal

from django.db import transaction, IntegrityError
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiExample
from drf_spectacular.types import OpenApiTypes
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from app.api.serializers import PaymentInputSerializer
from app.models import LedgerEntry, OutboxEvent, Payment
from app.services.split_calculator import calculate_payment


def _payload_hash(data: dict) -> str:
    canonical = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _build_response(payment: Payment) -> dict:
    entries = payment.ledger_entries.all()
    outbox = payment.outbox_event
    return {
        "payment_id": f"pmt_{str(payment.id).replace('-', '')[:12]}",
        "status": payment.status,
        "gross_amount": float(payment.gross_amount),
        "platform_fee_amount": float(payment.platform_fee_amount),
        "net_amount": float(payment.net_amount),
        "receivables": [
            {"recipient_id": e.recipient_id, "role": e.role, "amount": float(e.amount)}
            for e in entries
        ],
        "outbox_event": {
            "type": outbox.type,
            "status": outbox.status,
        },
    }


class PaymentView(APIView):
    @extend_schema(
        summary="Confirmar pagamento",
        description=(
            "Captura um pagamento, calcula taxa da plataforma, distribui o split entre os recebedores, "
            "gera entradas de ledger e registra um evento outbox `payment_captured`.\n\n"
            "**Idempotência:** o header `Idempotency-Key` é obrigatório. "
            "Mesma key + mesmo payload retorna o resultado original sem duplicar registros. "
            "Mesma key + payload diferente retorna `409 Conflict`.\n\n"
            "**Taxas:**\n"
            "- PIX: 0%\n"
            "- CARD 1x: 3,99%\n"
            "- CARD Nx: 4,99% + 2% × (N−1) — ex.: 3x = 8,99%"
        ),
        parameters=[
            OpenApiParameter(
                name="Idempotency-Key",
                location=OpenApiParameter.HEADER,
                required=True,
                type=OpenApiTypes.STR,
                description="Chave única por operação (UUID recomendado). Garante que retries não dupliquem registros.",
                examples=[
                    OpenApiExample("UUID v4", value="550e8400-e29b-41d4-a716-446655440000"),
                ],
            )
        ],
        request=PaymentInputSerializer,
        responses={
            201: {
                "description": "Pagamento capturado com sucesso.",
                "example": {
                    "payment_id": "pmt_550e8400e29b",
                    "status": "captured",
                    "gross_amount": 297.00,
                    "platform_fee_amount": 26.70,
                    "net_amount": 270.30,
                    "receivables": [
                        {"recipient_id": "producer_1", "role": "producer", "amount": 189.21},
                        {"recipient_id": "affiliate_9", "role": "affiliate", "amount": 81.09},
                    ],
                    "outbox_event": {"type": "payment_captured", "status": "pending"},
                },
            },
            200: {"description": "Idempotência: mesma key + mesmo payload — resultado original retornado."},
            400: {"description": "Payload inválido ou header `Idempotency-Key` ausente."},
            409: {"description": "Mesma `Idempotency-Key` usada com payload diferente."},
        },
        examples=[
            OpenApiExample(
                "CARD 3x — split 70/30",
                request_only=True,
                value={
                    "amount": "297.00",
                    "currency": "BRL",
                    "payment_method": "card",
                    "installments": 3,
                    "splits": [
                        {"recipient_id": "producer_1", "role": "producer", "percent": 70},
                        {"recipient_id": "affiliate_9", "role": "affiliate", "percent": 30},
                    ],
                },
            ),
            OpenApiExample(
                "PIX — split único 100%",
                request_only=True,
                value={
                    "amount": "500.00",
                    "currency": "BRL",
                    "payment_method": "pix",
                    "splits": [
                        {"recipient_id": "seller_1", "role": "producer", "percent": 100},
                    ],
                },
            ),
        ],
    )
    def post(self, request):
        idempotency_key = request.headers.get("Idempotency-Key")
        if not idempotency_key:
            return Response({"detail": "Idempotency-Key header is required."}, status=status.HTTP_400_BAD_REQUEST)

        serializer = PaymentInputSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated = serializer.validated_data
        incoming_hash = _payload_hash(request.data)

        existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            if existing.payload_hash != incoming_hash:
                return Response(
                    {"detail": "Idempotency-Key already used with a different payload."},
                    status=status.HTTP_409_CONFLICT,
                )
            return Response(_build_response(existing), status=status.HTTP_200_OK)

        result = calculate_payment(
            gross_amount=Decimal(str(validated["amount"])),
            payment_method=validated["payment_method"],
            installments=validated["installments"],
            splits=[
                {"recipient_id": s["recipient_id"], "role": s["role"], "percent": s["percent"]}
                for s in validated["splits"]
            ],
        )

        try:
            with transaction.atomic():
                payment = Payment.objects.create(
                    status=Payment.STATUS_CAPTURED,
                    gross_amount=result["gross_amount"],
                    platform_fee_amount=result["platform_fee_amount"],
                    net_amount=result["net_amount"],
                    payment_method=validated["payment_method"].lower(),
                    installments=validated["installments"],
                    idempotency_key=idempotency_key,
                    payload_hash=incoming_hash,
                )
                for entry in result["receivables"]:
                    LedgerEntry.objects.create(
                        payment=payment,
                        recipient_id=entry["recipient_id"],
                        role=entry["role"],
                        amount=entry["amount"],
                    )
                OutboxEvent.objects.create(
                    payment=payment,
                    type="payment_captured",
                    payload={
                        "payment_id": str(payment.id),
                        "gross_amount": str(result["gross_amount"]),
                        "net_amount": str(result["net_amount"]),
                        "payment_method": validated["payment_method"].lower(),
                    },
                    status=OutboxEvent.STATUS_PENDING,
                )
        except IntegrityError:
            existing = Payment.objects.get(idempotency_key=idempotency_key)
            if existing.payload_hash != incoming_hash:
                return Response(
                    {"detail": "Idempotency-Key already used with a different payload."},
                    status=status.HTTP_409_CONFLICT,
                )
            return Response(_build_response(existing), status=status.HTTP_200_OK)

        return Response(_build_response(payment), status=status.HTTP_201_CREATED)


class QuoteView(APIView):
    @extend_schema(
        summary="Simular cálculo (sem persistência)",
        description=(
            "Calcula taxas e split sem persistir nenhum dado. Útil para exibir o breakdown de valores "
            "ao comprador antes de confirmar o pagamento.\n\n"
            "Não requer `Idempotency-Key`."
        ),
        request=PaymentInputSerializer,
        responses={
            200: {
                "description": "Valores calculados.",
                "example": {
                    "gross_amount": 297.00,
                    "platform_fee_amount": 26.70,
                    "net_amount": 270.30,
                    "receivables": [
                        {"recipient_id": "producer_1", "role": "producer", "amount": 189.21},
                        {"recipient_id": "affiliate_9", "role": "affiliate", "amount": 81.09},
                    ],
                },
            },
            400: {"description": "Payload inválido."},
        },
        examples=[
            OpenApiExample(
                "CARD 3x — split 70/30",
                request_only=True,
                value={
                    "amount": "297.00",
                    "currency": "BRL",
                    "payment_method": "card",
                    "installments": 3,
                    "splits": [
                        {"recipient_id": "producer_1", "role": "producer", "percent": 70},
                        {"recipient_id": "affiliate_9", "role": "affiliate", "percent": 30},
                    ],
                },
            ),
        ],
    )
    def post(self, request):
        serializer = PaymentInputSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        validated = serializer.validated_data
        result = calculate_payment(
            gross_amount=Decimal(str(validated["amount"])),
            payment_method=validated["payment_method"],
            installments=validated["installments"],
            splits=[
                {"recipient_id": s["recipient_id"], "role": s["role"], "percent": s["percent"]}
                for s in validated["splits"]
            ],
        )

        return Response({
            "gross_amount": float(result["gross_amount"]),
            "platform_fee_amount": float(result["platform_fee_amount"]),
            "net_amount": float(result["net_amount"]),
            "receivables": [
                {"recipient_id": e["recipient_id"], "role": e["role"], "amount": float(e["amount"])}
                for e in result["receivables"]
            ],
        })
