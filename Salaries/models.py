from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models

from Tenancy.models import TenantScopedModel

from Employees.models import Employee


class Salary(TenantScopedModel):

    employee = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="salaries"
    )

    periodo = models.DateField()

    fecha_liquidacion = models.DateField(auto_now_add=True)
    fecha_pago_prevista = models.DateField(null=True, blank=True)

    importe_recibo = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0.00"))]
    )

    ajuste_efectivo = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0.00"))]
    )

    moneda = models.CharField(max_length=3, default="ARS")

    recibo_entregado = models.BooleanField(default=False)
    fecha_entrega_recibo = models.DateField(null=True, blank=True)
    recibo_firmado = models.BooleanField(default=False)

    transferencia_realizada = models.BooleanField(default=False)
    efectivo_entregado = models.BooleanField(default=False)

    observaciones = models.TextField(blank=True)

    anulado = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "Salaries"
        ordering = ["-periodo", "employee__apellido", "employee__nombre"]

        constraints = [
            models.UniqueConstraint(
                fields=["employee", "periodo"],
                name="unique_employee_salary_period"
            )
        ]

    def __str__(self):
        return f"{self.employee} - {self.periodo:%m/%Y}"

    @property
    def descuentos_total(self):
        return sum(
            (discount.importe for discount in self.discounts.all()),
            Decimal("0.00")
        )

    @property
    def adicionales_total(self):
        return sum(
            (additional.importe for additional in self.additionals.all()),
            Decimal("0.00")
        )

    @property
    def transferencia_real(self):
        return self.importe_recibo - self.descuentos_total

    @property
    def efectivo(self):
        return self.ajuste_efectivo

    @property
    def sueldo_total(self):
        return (
            self.transferencia_real
            + self.ajuste_efectivo
            + self.adicionales_total
        )

    @property
    def garnishments_total(self):
        return sum((item.importe for item in self.garnishments.all()), Decimal("0.00"))

    @property
    def pending_garnishments_total(self):
        return sum((item.importe for item in self.garnishments.all() if not item.transferred), Decimal("0.00"))

    @property
    def transferred_garnishments_total(self):
        return sum((item.importe for item in self.garnishments.all() if item.transferred), Decimal("0.00"))

    @property
    def company_total_outflow(self):
        return self.sueldo_total + self.garnishments_total

    @property
    def estado(self):
        if self.anulado:
            return "ANULADO"

        return "LIQUIDADO"


class SalaryDiscount(TenantScopedModel):

    salary = models.ForeignKey(
        Salary,
        on_delete=models.CASCADE,
        related_name="discounts"
    )

    descripcion = models.CharField(max_length=255)

    importe = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))]
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "SalaryDiscounts"
        ordering = ["id"]

    def __str__(self):
        return f"{self.salary} - {self.descripcion}"


class SalaryAdditional(TenantScopedModel):

    salary = models.ForeignKey(
        Salary,
        on_delete=models.CASCADE,
        related_name="additionals"
    )

    descripcion = models.CharField(max_length=255)

    importe = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))]
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "SalaryAdditionals"
        ordering = ["id"]

    def __str__(self):
        return f"{self.salary} - {self.descripcion}"


class SalaryGarnishment(TenantScopedModel):
    class Type(models.TextChoices):
        GARNISHMENT = "EMBARGO", "Embargo"
        SUSPENSION = "SUSPENSION", "Suspensión"

    salary = models.ForeignKey(Salary, on_delete=models.CASCADE, related_name="garnishments")
    type = models.CharField(max_length=12, choices=Type.choices, default=Type.GARNISHMENT)
    beneficiary_name = models.CharField(max_length=200)
    beneficiary_document = models.CharField(max_length=50, blank=True)
    payment_reference = models.CharField(max_length=120, blank=True)
    bank_account = models.CharField(max_length=120, blank=True)
    importe = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    transferred = models.BooleanField(default=False)
    transfer_date = models.DateField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "SalaryGarnishments"
        ordering = ["id"]
