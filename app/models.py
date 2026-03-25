import uuid
from django.db import models


class Payment(models.Model):
    STATUS_CAPTURED = "captured"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=20, default=STATUS_CAPTURED)
    gross_amount = models.DecimalField(max_digits=12, decimal_places=2)
    platform_fee_amount = models.DecimalField(max_digits=12, decimal_places=2)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_method = models.CharField(max_length=10)
    installments = models.IntegerField(default=1)
    idempotency_key = models.CharField(max_length=255, unique=True)
    payload_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "payments"


class LedgerEntry(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="ledger_entries")
    recipient_id = models.CharField(max_length=255)
    role = models.CharField(max_length=50)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ledger_entries"


class OutboxEvent(models.Model):
    STATUS_PENDING = "pending"
    STATUS_PUBLISHED = "published"

    payment = models.OneToOneField(Payment, on_delete=models.CASCADE, related_name="outbox_event")
    type = models.CharField(max_length=50)
    payload = models.JSONField()
    status = models.CharField(max_length=20, default=STATUS_PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "outbox_events"
