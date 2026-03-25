from decimal import Decimal
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework import status

from app.models import Payment, LedgerEntry, OutboxEvent
from app.services.split_calculator import calculate_payment


class SplitCalculatorTests(TestCase):
    def test_pix_zero_fee_single_recipient(self):
        result = calculate_payment(
            gross_amount=Decimal("100.00"),
            payment_method="pix",
            installments=1,
            splits=[{"recipient_id": "seller_1", "role": "producer", "percent": Decimal("100")}],
        )
        self.assertEqual(result["platform_fee_amount"], Decimal("0.00"))
        self.assertEqual(result["net_amount"], Decimal("100.00"))
        self.assertEqual(result["receivables"][0]["amount"], Decimal("100.00"))

    def test_card_3x_split_70_30(self):
        result = calculate_payment(
            gross_amount=Decimal("297.00"),
            payment_method="card",
            installments=3,
            splits=[
                {"recipient_id": "producer_1", "role": "producer", "percent": Decimal("70")},
                {"recipient_id": "affiliate_9", "role": "affiliate", "percent": Decimal("30")},
            ],
        )
        expected_fee_rate = Decimal("0.0499") + Decimal("0.04")
        expected_fee = (Decimal("297.00") * expected_fee_rate).quantize(Decimal("0.01"))
        expected_net = Decimal("297.00") - expected_fee

        self.assertEqual(result["platform_fee_amount"], expected_fee)
        self.assertEqual(result["net_amount"], expected_net)

        total_receivables = sum(r["amount"] for r in result["receivables"])
        self.assertEqual(total_receivables, expected_net)

    def test_rounding_cent_remainder(self):
        result = calculate_payment(
            gross_amount=Decimal("10.00"),
            payment_method="pix",
            installments=1,
            splits=[
                {"recipient_id": "a", "role": "producer", "percent": Decimal("33.33")},
                {"recipient_id": "b", "role": "affiliate", "percent": Decimal("33.33")},
                {"recipient_id": "c", "role": "affiliate", "percent": Decimal("33.34")},
            ],
        )
        total = sum(r["amount"] for r in result["receivables"])
        self.assertEqual(total, result["net_amount"])

    def test_card_fee_rates(self):
        r1 = calculate_payment(Decimal("100"), "card", 1, [{"recipient_id": "x", "role": "r", "percent": Decimal("100")}])
        self.assertEqual(r1["platform_fee_amount"], Decimal("3.99"))

        r2 = calculate_payment(Decimal("100"), "card", 2, [{"recipient_id": "x", "role": "r", "percent": Decimal("100")}])
        self.assertEqual(r2["platform_fee_amount"], Decimal("6.99"))

        r12 = calculate_payment(Decimal("100"), "card", 12, [{"recipient_id": "x", "role": "r", "percent": Decimal("100")}])
        self.assertEqual(r12["platform_fee_amount"], Decimal("26.99"))


class PaymentAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.url = "/api/v1/payments"
        self.valid_payload = {
            "amount": "297.00",
            "currency": "BRL",
            "payment_method": "card",
            "installments": 3,
            "splits": [
                {"recipient_id": "producer_1", "role": "producer", "percent": 70},
                {"recipient_id": "affiliate_9", "role": "affiliate", "percent": 30},
            ],
        }

    def _post(self, payload, key="test-key-1"):
        return self.client.post(self.url, payload, format="json", HTTP_IDEMPOTENCY_KEY=key)

    def test_payment_created_successfully(self):
        resp = self._post(self.valid_payload)
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        data = resp.json()
        self.assertEqual(data["status"], "captured")
        self.assertIn("payment_id", data)
        self.assertEqual(data["outbox_event"]["status"], "pending")
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(LedgerEntry.objects.count(), 2)
        self.assertEqual(OutboxEvent.objects.count(), 1)

    def test_idempotency_same_key_same_payload_no_duplicate(self):
        self._post(self.valid_payload, key="idem-key-1")
        resp2 = self._post(self.valid_payload, key="idem-key-1")
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)
        self.assertEqual(Payment.objects.count(), 1)

    def test_idempotency_same_key_different_payload_returns_conflict(self):
        self._post(self.valid_payload, key="conflict-key-1")
        different_payload = {**self.valid_payload, "amount": "100.00"}
        resp2 = self._post(different_payload, key="conflict-key-1")
        self.assertEqual(resp2.status_code, status.HTTP_409_CONFLICT)

    def test_missing_idempotency_key_returns_400(self):
        resp = self.client.post(self.url, self.valid_payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_pix_no_installments_allowed(self):
        payload = {
            "amount": "100.00",
            "currency": "BRL",
            "payment_method": "pix",
            "installments": 3,
            "splits": [{"recipient_id": "x", "role": "producer", "percent": 100}],
        }
        resp = self._post(payload, key="pix-key-1")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_splits_percent_not_100_returns_400(self):
        payload = {
            "amount": "100.00",
            "currency": "BRL",
            "payment_method": "pix",
            "splits": [{"recipient_id": "x", "role": "producer", "percent": 50}],
        }
        resp = self._post(payload, key="split-key-1")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_net_equals_sum_of_receivables(self):
        resp = self._post(self.valid_payload)
        data = resp.json()
        total_recv = sum(r["amount"] for r in data["receivables"])
        self.assertAlmostEqual(total_recv, data["net_amount"], places=2)

    def test_pix_fee_zero(self):
        payload = {
            "amount": "500.00",
            "currency": "BRL",
            "payment_method": "pix",
            "splits": [{"recipient_id": "seller", "role": "producer", "percent": 100}],
        }
        resp = self._post(payload, key="pix-zero-fee")
        data = resp.json()
        self.assertEqual(data["platform_fee_amount"], 0.0)
        self.assertEqual(data["net_amount"], 500.0)


class QuoteAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.url = "/api/v1/checkout/quote"

    def test_quote_does_not_persist(self):
        payload = {
            "amount": "200.00",
            "currency": "BRL",
            "payment_method": "card",
            "installments": 1,
            "splits": [{"recipient_id": "x", "role": "producer", "percent": 100}],
        }
        resp = self.client.post(self.url, payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(Payment.objects.count(), 0)
        data = resp.json()
        self.assertIn("gross_amount", data)
        self.assertIn("net_amount", data)
