from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models

from Dashboard.composite import RegistroAdministrativo
from Tenancy.models import TenantScopedModel
from Employees.models import Employee, EmployeeGroup


class VatBeneficiary(TenantScopedModel):
    class DeliveryMethod(models.TextChoices):
        CASH = "EFECTIVO", "Efectivo"
        TRANSFER = "TRANSFERENCIA", "Transferencia"

    nombre = models.CharField(max_length=100)
    apellido = models.CharField(max_length=100)
    delivery_method = models.CharField(max_length=20, choices=DeliveryMethod.choices)
    # Vínculo opcional con un empleado, para filtrar el dashboard (CU-003-006).
    employee = models.ForeignKey(Employee, on_delete=models.SET_NULL, null=True, blank=True, related_name="vat_beneficiaries")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "VatBeneficiaries"
        ordering = ["apellido", "nombre"]

    def __str__(self):
        return f"{self.apellido}, {self.nombre}"


class VatRefundDetail(RegistroAdministrativo, TenantScopedModel):
    """Hoja «ReintegroIVA» del Composite del dashboard (CU-003-002)."""

    rubro_dashboard = "reintegros"

    beneficiary = models.ForeignKey(
        VatBeneficiary,
        on_delete=models.CASCADE,
        related_name="details",
    )
    period = models.DateField()
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    observation = models.CharField(max_length=255, blank=True)
    include_in_home_cash = models.BooleanField(default=False)
    cash_group = models.ForeignKey(EmployeeGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="cash_vat_refunds")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "VatRefundDetails"
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["beneficiary", "period"], name="vat_beneficiary_period_idx")]

    # --- RegistroAdministrativo (dashboard histórico) ---

    def importeComputable(self):
        return self.amount

    def periodoComputable(self):
        return self.period.replace(day=1)

    def componenteComputable(self):
        return f"beneficiario:{self.beneficiary_id}", str(self.beneficiary)

    def descripcion(self):
        return f"Reintegro a {self.beneficiary}"

    def movimiento(self):
        return {
            "fecha": self.period,
            "persona": str(self.beneficiary),
            "concepto": self.observation or "Reintegro de IVA",
            "detalle": self.beneficiary.get_delivery_method_display(),
        }
