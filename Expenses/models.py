from decimal import Decimal
from django.core.validators import MinValueValidator
from django.db import models

from Tenancy.models import TenantScopedModel
from Employees.models import EmployeeGroup


class Expense(TenantScopedModel):
    class Category(models.TextChoices):
        TAXES = "IMPUESTOS", "Impuestos"
        SERVICES = "SERVICIOS", "Servicios"
        MISC = "VARIOS", "Varios"

    class PaymentMethod(models.TextChoices):
        TRANSFER = "TRANSFERENCIA", "Transferencia"
        CASH = "EFECTIVO", "Efectivo"

    period = models.DateField()
    category = models.CharField(max_length=12, choices=Category.choices)
    description = models.CharField(max_length=160)
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal("0.01"))])
    copied_from = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="copies")
    observation = models.CharField(max_length=255, blank=True)
    payment_method = models.CharField(max_length=16, choices=PaymentMethod.choices, default=PaymentMethod.TRANSFER)
    is_paid = models.BooleanField(default=False)
    paid_at = models.DateField(null=True, blank=True)
    include_in_home_cash = models.BooleanField(default=False)
    cash_group = models.ForeignKey(EmployeeGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="cash_expenses")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "Expenses"
        ordering = ["category", "description", "id"]
        indexes = [models.Index(fields=["period", "category"], name="expense_period_category_idx")]


class ExpenseAttachment(TenantScopedModel):
    expense = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to="expenses/receipts/%Y/%m/")
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=120, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ExpenseAttachments"
        ordering = ["-created_at", "-id"]


class HomeCashSetting(TenantScopedModel):
    period = models.DateField()
    starlink_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"), validators=[MinValueValidator(Decimal("0.00"))])
    starlink_group = models.ForeignKey(EmployeeGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="starlink_cash_settings")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "HomeCashSettings"
        ordering = ["-period"]
        constraints = [models.UniqueConstraint(fields=["tenant", "period"], name="unique_home_cash_period_per_tenant")]
