from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from Tenancy.models import TenantScopedModel


class EmployeeGroup(TenantScopedModel):
    nombre = models.CharField(max_length=100)

    class Meta:
        db_table = "EmployeeGroups"
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "nombre"],
                name="unique_employee_group_per_tenant"
            )
        ]

    def __str__(self):
        return self.nombre


class EmployeePosition(TenantScopedModel):
    nombre = models.CharField(max_length=100)

    class Meta:
        db_table = "EmployeePositions"
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "nombre"],
                name="unique_employee_position_per_tenant"
            )
        ]

    def __str__(self):
        return self.nombre


class Employee(TenantScopedModel):
    """
    Legajo del empleado.

    Un empleado está activo mientras no tenga fecha de baja. La baja es
    lógica: el registro y sus antecedentes (sueldos, vacaciones, horarios)
    se conservan para su consulta.
    """

    class Estado(models.TextChoices):
        ACTIVO = "ACTIVO", "Activo"
        INACTIVO = "INACTIVO", "Inactivo"

    # Campos que se pueden cargar al registrar o modificar un empleado.
    CAMPOS_EDITABLES = (
        "nombre",
        "apellido",
        "direccion",
        "matricula",
        "gremio",
        "telefono",
        "group",
        "position",
        "fecha_nacimiento",
        "fecha_ingreso",
    )

    nombre = models.CharField(max_length=100)
    apellido = models.CharField(max_length=100)

    direccion = models.CharField(max_length=255, null=True, blank=True)
    matricula = models.CharField(max_length=100, null=True, blank=True)
    gremio = models.CharField(max_length=100, null=True, blank=True)
    telefono = models.CharField(max_length=50, null=True, blank=True)

    group = models.ForeignKey(
        EmployeeGroup,
        on_delete=models.SET_NULL,
        related_name="employees",
        null=True,
        blank=True
    )

    position = models.ForeignKey(
        EmployeePosition,
        on_delete=models.SET_NULL,
        related_name="employees",
        null=True,
        blank=True
    )

    fecha_nacimiento = models.DateField()
    fecha_ingreso = models.DateField(null=True, blank=True)
    fecha_baja = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "Employees"
        ordering = ["apellido", "nombre"]

    def __str__(self):
        return f"{self.apellido}, {self.nombre}"

    # ------------------------------------------------------------------
    # Estado
    # ------------------------------------------------------------------

    @property
    def activo(self):
        return self.fecha_baja is None

    @property
    def estado(self):
        return self.Estado.ACTIVO if self.activo else self.Estado.INACTIVO

    def vigente_en(self, inicio, fin):
        """
        Indica si la relación laboral estuvo vigente en algún día entre
        `inicio` y `fin` (ambos incluidos). Se usa para liquidar (CU-002-009).
        """
        if self.fecha_ingreso and self.fecha_ingreso > fin:
            return False

        return self.fecha_baja is None or self.fecha_baja >= inicio

    # ------------------------------------------------------------------
    # Operaciones de dominio usadas por OperacionEmpleado.aplicar()
    # ------------------------------------------------------------------

    @classmethod
    def crear(cls, datos):
        empleado = cls(**{campo: datos.get(campo) for campo in cls.CAMPOS_EDITABLES})
        empleado.save()
        return empleado

    def actualizar(self, datos):
        campos = [campo for campo in self.CAMPOS_EDITABLES if campo in datos]

        for campo in campos:
            setattr(self, campo, datos[campo])

        if campos:
            self.save(update_fields=campos)

        return self

    def dar_de_baja(self, fecha):
        self.fecha_baja = fecha
        self.save(update_fields=["fecha_baja"])
        return self

    def reincorporar(self):
        self.fecha_baja = None
        self.save(update_fields=["fecha_baja"])
        return self

    # ------------------------------------------------------------------
    # Vacaciones
    # ------------------------------------------------------------------

    def dias_vacaciones_por_antiguedad(self, anio):
        """
        Días de vacaciones anuales según la antigüedad al 31/12 del año
        (art. 150 de la Ley de Contrato de Trabajo). La empresa puede
        ajustar el valor en el saldo de cada empleado.
        """
        if not self.fecha_ingreso:
            return 14

        cierre = date(anio, 12, 31)
        antiguedad = cierre.year - self.fecha_ingreso.year - (
            (cierre.month, cierre.day) < (self.fecha_ingreso.month, self.fecha_ingreso.day)
        )

        if antiguedad >= 20:
            return 35
        if antiguedad >= 10:
            return 28
        if antiguedad >= 5:
            return 21
        return 14


class VacationBalance(TenantScopedModel):
    """Saldo de vacaciones de un empleado para un año calendario."""

    employee = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="vacation_balances"
    )

    anio = models.PositiveIntegerField()

    dias_asignados = models.PositiveIntegerField(
        validators=[MaxValueValidator(366)]
    )

    dias_tomados = models.PositiveIntegerField(default=0)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "VacationBalances"
        ordering = ["-anio", "employee__apellido", "employee__nombre"]
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "anio"],
                name="unique_employee_vacation_year"
            )
        ]

    def __str__(self):
        return f"{self.employee} - {self.anio}"

    @property
    def dias_disponibles(self):
        return self.dias_asignados - self.dias_tomados

    @classmethod
    def consultar(cls, employee, anio):
        """Saldo del año para mostrar: si todavía no existe, no lo crea."""
        saldo = cls.objects.filter(employee=employee, anio=anio).first()

        if saldo:
            return saldo

        return cls(
            employee=employee,
            anio=anio,
            dias_asignados=employee.dias_vacaciones_por_antiguedad(anio),
        )

    @classmethod
    def para(cls, employee, anio, bloquear=False):
        """Obtiene el saldo del año o lo crea con los días por antigüedad."""
        queryset = cls.objects.select_for_update() if bloquear else cls.objects

        saldo, _ = queryset.get_or_create(
            employee=employee,
            anio=anio,
            defaults={
                "dias_asignados": employee.dias_vacaciones_por_antiguedad(anio)
            }
        )

        return saldo


class VacationRequest(TenantScopedModel):
    """Solicitud de vacaciones de un empleado (CU-001-005)."""

    class Estado(models.TextChoices):
        PENDIENTE = "PENDIENTE", "Pendiente"
        APROBADA = "APROBADA", "Aprobada"
        RECHAZADA = "RECHAZADA", "Rechazada"
        CANCELADA = "CANCELADA", "Cancelada"

    employee = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="vacation_requests"
    )

    fecha_inicio = models.DateField()
    fecha_fin = models.DateField()
    dias = models.PositiveIntegerField()

    estado = models.CharField(
        max_length=10,
        choices=Estado.choices,
        default=Estado.PENDIENTE
    )

    observaciones = models.TextField(blank=True)
    motivo_rechazo = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+"
    )

    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+"
    )

    resolved_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "VacationRequests"
        ordering = ["-fecha_inicio", "-id"]

    def __str__(self):
        return f"{self.employee} - {self.fecha_inicio:%d/%m/%Y} a {self.fecha_fin:%d/%m/%Y}"

    @staticmethod
    def contar_dias(fecha_inicio, fecha_fin):
        """Las vacaciones se cuentan en días corridos."""
        return (fecha_fin - fecha_inicio).days + 1

    @property
    def anio(self):
        return self.fecha_inicio.year

    @classmethod
    def superpuestas(cls, employee, fecha_inicio, fecha_fin, excluir_id=None):
        queryset = cls.objects.filter(
            employee=employee,
            estado__in=[cls.Estado.PENDIENTE, cls.Estado.APROBADA],
            fecha_inicio__lte=fecha_fin,
            fecha_fin__gte=fecha_inicio,
        )

        if excluir_id:
            queryset = queryset.exclude(id=excluir_id)

        return queryset


class WorkShift(TenantScopedModel):
    """Horario asignado a un empleado para un día (CU-001-006)."""

    class Origen(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        ALEATORIO = "ALEATORIO", "Aleatorio"

    employee = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="work_shifts"
    )

    fecha = models.DateField()
    hora_inicio = models.TimeField()

    horas = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        validators=[
            MinValueValidator(Decimal("0.50")),
            MaxValueValidator(Decimal("24.00")),
        ]
    )

    origen = models.CharField(
        max_length=10,
        choices=Origen.choices,
        default=Origen.MANUAL
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "WorkShifts"
        ordering = ["fecha", "hora_inicio", "employee__apellido"]
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "fecha"],
                name="unique_employee_shift_day"
            )
        ]

    def __str__(self):
        return f"{self.employee} - {self.fecha:%d/%m/%Y} {self.hora_inicio:%H:%M}"

    @property
    def hora_fin(self):
        inicio = datetime.combine(self.fecha, self.hora_inicio)
        return (inicio + timedelta(hours=float(self.horas))).time()

    @property
    def termina_al_dia_siguiente(self):
        inicio = datetime.combine(self.fecha, self.hora_inicio)
        return (inicio + timedelta(hours=float(self.horas))).date() > self.fecha
