from decimal import Decimal
from django.core.validators import MinValueValidator
from django.db import models

from Dashboard.composite import RegistroAdministrativo
from Tenancy.models import TenantScopedModel
from Employees.models import Employee, EmployeeGroup


class Expense(RegistroAdministrativo, TenantScopedModel):
    """Hoja «Gasto» del Composite del dashboard (CU-003-004)."""

    rubro_dashboard = "gastos"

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
    # Vínculo opcional con un empleado (RF-11), para filtrar el dashboard (CU-003-006).
    employee = models.ForeignKey(Employee, on_delete=models.SET_NULL, null=True, blank=True, related_name="expenses")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "Expenses"
        ordering = ["category", "description", "id"]
        indexes = [models.Index(fields=["period", "category"], name="expense_period_category_idx")]

    # --- RegistroAdministrativo (dashboard histórico) ---

    def importeComputable(self):
        return self.amount or Decimal("0.00")

    def periodoComputable(self):
        return self.period.replace(day=1)

    def componenteComputable(self):
        return f"categoria:{self.category}", self.get_category_display()

    def descripcion(self):
        return self.description

    def movimiento(self):
        return {
            "fecha": self.period,
            "persona": f"{self.employee.apellido}, {self.employee.nombre}" if self.employee_id else "",
            "concepto": self.description,
            "detalle": self.get_category_display(),
        }

    def comprobantes(self):
        return [
            {"id": item.id, "nombre": item.original_name, "content_type": item.content_type, "size": item.size}
            for item in self.attachments.all()
        ]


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
