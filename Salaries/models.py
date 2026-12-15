from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models

from Dashboard.composite import RegistroAdministrativo
from Tenancy.models import TenantScopedModel

from Employees.models import Employee


class Salary(RegistroAdministrativo, TenantScopedModel):
    """Hoja «LiquidacionSueldo» del Composite del dashboard (CU-003-001)."""

    rubro_dashboard = "sueldos"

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

    @classmethod
    def existe(cls, employee_id, periodo, excluir_id=None):
        """¿Ya hay una liquidación del empleado en ese período? (CU-002-009, paso 3)"""
        queryset = cls.objects.filter(employee_id=employee_id, periodo=periodo)

        if excluir_id:
            queryset = queryset.exclude(id=excluir_id)

        return queryset.exists()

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

    # --- RegistroAdministrativo (dashboard histórico) ---

    def importeComputable(self):
        return self.sueldo_total

    def monedaComputable(self):
        return self.moneda

    def periodoComputable(self):
        return self.periodo

    def componenteComputable(self):
        return f"empleado:{self.employee_id}", f"{self.employee.apellido}, {self.employee.nombre}"

    def descripcion(self):
        return f"Liquidación de {self.employee.apellido}, {self.employee.nombre}"

    def movimiento(self):
        return {
            "fecha": self.periodo,
            "persona": f"{self.employee.apellido}, {self.employee.nombre}",
            "concepto": "Recibo + efectivo + adicionales − descuentos",
            "detalle": "Transferencia realizada" if self.transferencia_realizada else "Transferencia pendiente",
        }

    def comprobantes(self):
        return [
            {"id": item.id, "nombre": item.original_name, "content_type": item.content_type, "size": item.size}
            for item in self.documents.all()
        ]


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


class SalaryPeriod(TenantScopedModel):
    """
    Estado de un período de liquidación de la empresa (CU-002-009, paso 5).

    Un período sin registro está abierto. Cuando se cierra, ya no se pueden
    registrar ni modificar liquidaciones de ese mes.
    """

    periodo = models.DateField()
    cerrado = models.BooleanField(default=False)
    cerrado_at = models.DateTimeField(null=True, blank=True)
    cerrado_por = models.CharField(max_length=150, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "SalaryPeriods"
        ordering = ["-periodo"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "periodo"],
                name="unique_tenant_salary_period"
            )
        ]

    def __str__(self):
        return f"{self.periodo:%m/%Y} ({'cerrado' if self.cerrado else 'abierto'})"

    @classmethod
    def esta_cerrado(cls, periodo):
        return cls.objects.filter(periodo=periodo, cerrado=True).exists()


class SalaryDocument(TenantScopedModel):
    """Documentación adjunta a una liquidación (CU-002-003)."""

    class Tipo(models.TextChoices):
        COMPROBANTE = "COMPROBANTE", "Comprobante de transferencia"
        OTRO = "OTRO", "Otro archivo"

    salary = models.ForeignKey(Salary, on_delete=models.CASCADE, related_name="documents")
    tipo = models.CharField(max_length=12, choices=Tipo.choices, default=Tipo.OTRO)
    file = models.FileField(upload_to="salaries/documents/%Y/%m/")
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=120, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "SalaryDocuments"
        ordering = ["tipo", "id"]

    def __str__(self):
        return f"{self.salary} - {self.original_name}"
