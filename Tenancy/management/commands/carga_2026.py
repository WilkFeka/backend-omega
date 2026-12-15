"""
Carga masiva de datos de prueba del año 2026 para una empresa.

    python manage.py carga_2026                 # carga (tenant 1 por defecto)
    python manage.py carga_2026 --deshacer      # borra exactamente lo que cargó

No modifica empleados ni datos existentes: solo agrega registros donde no hay
(un sueldo por empleado y período, saldos de vacaciones nuevos, etc.). Cada id
creado se guarda en carga_2026_ids.json para poder deshacer la carga.

Carga:
  - Grupos de permisos (Empleados, Administración, Supervisión).
  - Usuarios de prueba (@reyser.test) vinculados a los empleados sin usuario,
    más un usuario de RR. HH. y uno de supervisión.
  - Sueldos de enero a noviembre (con SAC en junio, anticipos y adicionales).
  - Solicitudes de vacaciones (aprobadas, pendientes, rechazadas y canceladas)
    con su saldo anual.
  - Horarios de todo el año (sin feriados, vacaciones ni días fuera de la
    relación laboral).
  - Gastos mensuales de enero a noviembre.
  - Préstamos a empleados (cuotas descontadas del sueldo) y a personas externas.
  - Beneficiarios y detalles de reintegro de IVA.

    python manage.py carga_2026 --extra   # suma préstamos y reintegros a una carga ya hecha
"""

import json
import random
import unicodedata
from datetime import date, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from Employees.models import Employee, VacationBalance, VacationRequest, WorkShift
from Expenses.models import Expense
from Loans.models import Loan, LoanInstallment
from Loans.views import add_months, create_installments
from Salaries.models import Salary, SalaryAdditional, SalaryDiscount
from Tenancy.context import tenant_context
from Tenancy.models import TenantMembership
from Users.models import PermissionGroup
from VatRefunds.models import VatBeneficiary, VatRefundDetail

ANIO = 2026
MARCA = "Carga de datos 2026"
DOMINIO = "reyser.test"
# Contraseña de los usuarios de prueba (solo para desarrollo).
PASSWORD_PRUEBA = "Prueba2026!"
MANIFIESTO = Path(settings.BASE_DIR) / "carga_2026_ids.json"

# Feriados nacionales inamovibles de 2026 (sin trabajo programado).
FERIADOS = {
    date(ANIO, 1, 1), date(ANIO, 3, 24), date(ANIO, 4, 2), date(ANIO, 4, 3), date(ANIO, 5, 1),
    date(ANIO, 5, 25), date(ANIO, 6, 20), date(ANIO, 7, 9), date(ANIO, 12, 8), date(ANIO, 12, 25),
}

GRUPOS_PERMISOS = [
    ("Empleados", "Acceso al portal del empleado.", ["portal"]),
    (
        "Administración",
        "Gestión administrativa completa.",
        ["inicio", "dashboard", "sandbox", "empleados", "sueldos", "prestamos", "reintegro_iva", "gastos"],
    ),
    ("Supervisión", "Consulta de personal, horarios y tablero.", ["inicio", "dashboard", "empleados"]),
]

# Gastos mensuales: (categoría, descripción, importe de enero, aumento mensual, medio de pago)
GASTOS = [
    (Expense.Category.SERVICES, "Starlink", Decimal("52000"), Decimal("0.025"), Expense.PaymentMethod.TRANSFER),
    (Expense.Category.SERVICES, "Energía eléctrica", Decimal("185000"), Decimal("0.03"), Expense.PaymentMethod.TRANSFER),
    (Expense.Category.SERVICES, "Telefonía móvil", Decimal("68000"), Decimal("0.025"), Expense.PaymentMethod.TRANSFER),
    (Expense.Category.TAXES, "Ingresos Brutos", Decimal("420000"), Decimal("0.02"), Expense.PaymentMethod.TRANSFER),
    (Expense.Category.TAXES, "Tasa municipal", Decimal("95000"), Decimal("0.02"), Expense.PaymentMethod.TRANSFER),
    (Expense.Category.MISC, "Honorarios contables", Decimal("350000"), Decimal("0.02"), Expense.PaymentMethod.TRANSFER),
    (Expense.Category.MISC, "Artículos de limpieza", Decimal("45000"), Decimal("0.03"), Expense.PaymentMethod.CASH),
]

# Último período con cuotas cobradas (diciembre todavía está en curso).
ULTIMO_COBRADO = date(ANIO, 11, 1)

# Préstamos a empleados: (índice en la lista de empleados activos, importe, cuotas, mes de entrega)
PRESTAMOS_EMPLEADOS = [
    (0, Decimal("600000"), 6, 2), (2, Decimal("1200000"), 12, 3), (4, Decimal("350000"), 3, 4),
    (6, Decimal("900000"), 6, 6), (8, Decimal("450000"), 4, 8), (10, Decimal("1500000"), 10, 9),
    (12, Decimal("300000"), 3, 10), (1, Decimal("800000"), 8, 11),
]

# Préstamos a personas externas: (nombre, importe, cuotas, mes, medio de entrega, anulado)
PRESTAMOS_EXTERNOS = [
    ("Transportes del Litoral", Decimal("2500000"), 10, 1, Loan.DeliveryMethod.TRANSFER, False),
    ("Gómez, Ricardo", Decimal("400000"), 4, 5, Loan.DeliveryMethod.CASH, False),
    ("Taller Mecánico San José", Decimal("1800000"), 6, 7, Loan.DeliveryMethod.TRANSFER, False),
    ("Ferreyra, Laura", Decimal("250000"), 2, 9, Loan.DeliveryMethod.CASH, True),
]

# Beneficiarios nuevos de reintegro de IVA: (nombre, apellido, medio, apellido del empleado vinculado o None)
BENEFICIARIOS_IVA = [
    ("Carlos", "Serafino", VatBeneficiary.DeliveryMethod.TRANSFER, "Serafino"),
    ("Sergio", "Ippolito", VatBeneficiary.DeliveryMethod.CASH, "Ippolito"),
    ("Nicolas", "Cacho", VatBeneficiary.DeliveryMethod.TRANSFER, "Cacho"),
    ("Mariela", "Quiroga", VatBeneficiary.DeliveryMethod.CASH, None),
]


def centavos(valor):
    return Decimal(valor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def slug(texto):
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return "".join(c for c in texto.lower() if c.isalnum())


def ultimo_dia(mes):
    siguiente = date(ANIO + (mes == 12), mes % 12 + 1, 1)
    return siguiente - timedelta(days=1)


class Command(BaseCommand):
    help = "Carga datos de prueba de 2026 (usuarios, sueldos, vacaciones, horarios y gastos) sin tocar empleados."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", type=int, default=1)
        parser.add_argument("--deshacer", action="store_true", help="Borra lo cargado según el manifiesto.")
        parser.add_argument("--prueba", action="store_true", help="Hace la carga y la revierte (no guarda nada).")
        parser.add_argument("--extra", action="store_true", help="Suma préstamos y reintegros a la carga existente.")

    def handle(self, *args, tenant, deshacer, prueba, extra, **options):
        with tenant_context(tenant):
            if deshacer:
                self.deshacer()
            else:
                previos = json.loads(MANIFIESTO.read_text())["ids"] if MANIFIESTO.exists() else None
                if previos is not None and not extra:
                    raise CommandError(f"Ya hay una carga registrada en {MANIFIESTO.name}. Deshacela primero o usá --extra.")
                if extra and previos is None:
                    raise CommandError("--extra necesita una carga previa.")
                if extra and "Loan" in previos:
                    raise CommandError("Los préstamos y reintegros ya están cargados.")
                self.ids = {}
                self.rng = random.Random(ANIO)
                self.tenant_id = tenant
                with transaction.atomic():
                    if extra:
                        self.preparar()
                        self.sueldos_cargados = set(previos.get("Salary", []))
                        self.cargar_financiero()
                    else:
                        self.cargar()
                    if prueba:
                        transaction.set_rollback(True)
                for modelo, ids in self.ids.items():
                    self.stdout.write(f"{modelo}: {len(ids)}")
                if prueba:
                    self.stdout.write(self.style.WARNING("Prueba: no se guardó nada."))
                    return
                if previos:
                    for modelo, ids in previos.items():
                        self.ids[modelo] = ids + self.ids.get(modelo, [])
                MANIFIESTO.write_text(json.dumps({"tenant": tenant, "ids": self.ids}, indent=2))
                self.stdout.write(self.style.SUCCESS(f"Carga completa. Manifiesto: {MANIFIESTO}"))

    # ------------------------------------------------------------------

    def registrar(self, objeto):
        self.ids.setdefault(type(objeto).__name__, []).append(objeto.id)
        return objeto

    def preparar(self):
        self.empleados = list(Employee.objects.select_related("group", "position").order_by("id"))
        self.admin = get_user_model().objects.filter(is_staff=True, tenantmembership__tenant_id=self.tenant_id).order_by("id").first()

    def cargar(self):
        self.preparar()

        grupos = self.cargar_grupos_permisos()
        usuarios = self.cargar_usuarios(grupos)
        self.cargar_sueldos()
        self.cargar_vacaciones(usuarios)
        self.cargar_horarios()
        self.cargar_gastos()
        self.sueldos_cargados = set(self.ids.get("Salary", []))
        self.cargar_financiero()

    def cargar_financiero(self):
        self.cargar_prestamos()
        self.cargar_reintegros()

    # ---------------------------- Permisos y usuarios ----------------------------

    def cargar_grupos_permisos(self):
        grupos = {}
        for nombre, descripcion, secciones in GRUPOS_PERMISOS:
            grupo = PermissionGroup.objects.filter(nombre=nombre).first()
            if not grupo:
                grupo = self.registrar(PermissionGroup.objects.create(nombre=nombre, descripcion=descripcion, secciones=secciones))
            grupos[nombre] = grupo
        return grupos

    def crear_usuario(self, username, nombre, apellido, grupo, employee=None):
        User = get_user_model()
        if User.objects.filter(username=username).exists():
            return None
        usuario = self.registrar(User.objects.create_user(
            username=username, email=f"{username}@{DOMINIO}", password=PASSWORD_PRUEBA,
            first_name=nombre, last_name=apellido,
        ))
        membresia = TenantMembership.objects.create(user=usuario, tenant_id=self.tenant_id, active=True, employee=employee)
        membresia.grupos.add(grupo)
        return usuario

    def cargar_usuarios(self, grupos):
        vinculados = set(TenantMembership.objects.filter(employee__isnull=False).values_list("employee_id", flat=True))
        usuarios = {}

        for empleado in self.empleados:
            if empleado.id in vinculados or not empleado.activo:
                continue
            username = f"{slug(empleado.nombre)}.{slug(empleado.apellido)}"
            usuario = self.crear_usuario(username, empleado.nombre, empleado.apellido, grupos["Empleados"], empleado)
            if usuario:
                usuarios[empleado.id] = usuario

        self.crear_usuario("rrhh", "Recursos", "Humanos", grupos["Administración"])
        self.crear_usuario("supervision", "Supervisión", "Planta", grupos["Supervisión"])
        return usuarios

    # ---------------------------- Sueldos ----------------------------

    def sueldo_de_agosto(self, empleado):
        """Sueldo total de referencia en agosto: el liquidado, o uno según el grupo."""
        agosto = Salary.objects.filter(employee=empleado, periodo=date(ANIO, 8, 1), anulado=False).first()
        if agosto and agosto.importe_recibo > 1000:
            return agosto.importe_recibo + agosto.ajuste_efectivo
        base = Decimal("3400000") if empleado.group and empleado.group.nombre == "Cargill" else Decimal("3050000")
        return base + Decimal(self.rng.randrange(0, 45)) * Decimal("10000")

    def cargar_sueldos(self):
        existentes = set(Salary.objects.values_list("employee_id", "periodo"))

        for empleado in self.empleados:
            agosto = self.sueldo_de_agosto(empleado)

            for mes in range(1, 12):
                periodo = date(ANIO, mes, 1)
                if (empleado.id, periodo) in existentes or not empleado.vigente_en(periodo, ultimo_dia(mes)):
                    continue

                # Aumentos de 2,5 % mensuales: agosto es la referencia.
                total = centavos(agosto * Decimal("1.025") ** (mes - 8))
                recibo = centavos(total * Decimal("0.64"))
                pagado = mes <= 10

                sueldo = self.registrar(Salary.objects.create(
                    employee=empleado,
                    periodo=periodo,
                    fecha_pago_prevista=date(ANIO + (mes == 12), mes % 12 + 1, 5),
                    importe_recibo=recibo,
                    ajuste_efectivo=total - recibo,
                    recibo_entregado=pagado,
                    fecha_entrega_recibo=date(ANIO, mes + 1, 6) if pagado else None,
                    recibo_firmado=pagado,
                    transferencia_realizada=pagado or self.rng.random() < 0.5,
                    efectivo_entregado=pagado,
                    observaciones=MARCA,
                ))

                if mes == 6:
                    self.registrar(SalaryAdditional.objects.create(
                        salary=sueldo, descripcion="SAC 1.er semestre", importe=centavos(total / 2)))
                if self.rng.random() < 0.15:
                    self.registrar(SalaryAdditional.objects.create(
                        salary=sueldo, descripcion="Horas extra", importe=centavos(total * Decimal("0.06"))))
                if self.rng.random() < 0.12:
                    self.registrar(SalaryDiscount.objects.create(
                        salary=sueldo, descripcion="Anticipo de sueldo", importe=centavos(total * Decimal("0.10"))))

    # ---------------------------- Vacaciones ----------------------------

    def cargar_vacaciones(self, usuarios):
        # Empleados que ya tienen solicitudes o saldo 2026: no se tocan.
        con_datos = set(VacationRequest.objects.values_list("employee_id", flat=True)) | set(
            VacationBalance.objects.filter(anio=ANIO).values_list("employee_id", flat=True))
        candidatos = [e for e in self.empleados if e.id not in con_datos]
        ahora = timezone.now()

        for indice, empleado in enumerate(candidatos):
            asignados = empleado.dias_vacaciones_por_antiguedad(ANIO)
            tomados = 0
            autor = usuarios.get(empleado.id) or self.admin

            def solicitud(inicio, dias, estado, motivo=""):
                fin = inicio + timedelta(days=dias - 1)
                resuelta = estado != VacationRequest.Estado.PENDIENTE
                return self.registrar(VacationRequest.objects.create(
                    employee=empleado, fecha_inicio=inicio, fecha_fin=fin, dias=dias, estado=estado,
                    observaciones=MARCA, motivo_rechazo=motivo, created_by=autor,
                    resolved_by=self.admin if resuelta else None, resolved_at=ahora if resuelta else None,
                ))

            # Verano: 7 días escalonados entre enero y marzo (aprobadas).
            if empleado.vigente_en(date(ANIO, 1, 1), date(ANIO, 3, 31)):
                inicio = date(ANIO, 1, 5) + timedelta(days=7 * indice)
                solicitud(inicio, 7, VacationRequest.Estado.APROBADA)
                tomados += 7

            # Invierno: 5 días en julio para la mitad del personal.
            if indice % 2 == 0 and empleado.vigente_en(date(ANIO, 7, 1), date(ANIO, 7, 31)):
                solicitud(date(ANIO, 7, 13 + (indice % 4)), 5, VacationRequest.Estado.APROBADA)
                tomados += 5

            if not empleado.activo:
                pass
            elif indice % 3 == 0 and asignados - tomados >= 2:
                # Pendiente para fin de año, dentro del saldo disponible.
                solicitud(date(ANIO, 12, 28), min(asignados - tomados, 4), VacationRequest.Estado.PENDIENTE)
            elif indice % 3 == 1:
                solicitud(date(ANIO, 10, 5), 5, VacationRequest.Estado.RECHAZADA, "Período de alta demanda de cosecha.")
            else:
                solicitud(date(ANIO, 9, 21), 3, VacationRequest.Estado.CANCELADA)

            self.registrar(VacationBalance.objects.create(
                employee=empleado, anio=ANIO, dias_asignados=asignados, dias_tomados=tomados))

    # ---------------------------- Horarios ----------------------------

    def cargar_horarios(self):
        vacaciones = {}
        for item in VacationRequest.objects.filter(estado=VacationRequest.Estado.APROBADA, fecha_fin__gte=date(ANIO, 1, 1)):
            dia = item.fecha_inicio
            while dia <= item.fecha_fin:
                vacaciones.setdefault(item.employee_id, set()).add(dia)
                dia += timedelta(days=1)
        existentes = set(WorkShift.objects.values_list("employee_id", "fecha"))
        turnos_rotativos = [time(6, 0), time(14, 0), time(22, 0)]
        nuevos = []

        for indice, empleado in enumerate(self.empleados):
            cargill = bool(empleado.group and empleado.group.nombre == "Cargill")
            dia = date(ANIO, 1, 1)

            while dia.year == ANIO:
                semana = dia.isocalendar()[1]
                trabaja = (
                    dia not in FERIADOS
                    and dia not in vacaciones.get(empleado.id, set())
                    and (empleado.id, dia) not in existentes
                    and not (empleado.fecha_ingreso and dia < empleado.fecha_ingreso)
                    and not (empleado.fecha_baja and dia >= empleado.fecha_baja)
                )

                if trabaja and cargill:
                    # Lunes a viernes 06:00 × 8 h; sábados alternos 06:00 × 4 h.
                    if dia.weekday() < 5:
                        nuevos.append(WorkShift(employee=empleado, fecha=dia, hora_inicio=time(6, 0), horas=Decimal("8")))
                    elif dia.weekday() == 5 and (semana + indice) % 2 == 0:
                        nuevos.append(WorkShift(employee=empleado, fecha=dia, hora_inicio=time(6, 0), horas=Decimal("4")))
                elif trabaja and dia.weekday() < 6:
                    # Rotativo semanal mañana / tarde / noche, con un franco al azar de lunes a sábado.
                    franco = (semana * 7 + indice * 3) % 6
                    if dia.weekday() != franco:
                        nuevos.append(WorkShift(
                            employee=empleado, fecha=dia, hora_inicio=turnos_rotativos[(semana + indice) % 3],
                            horas=Decimal("8"), origen=WorkShift.Origen.ALEATORIO,
                        ))
                dia += timedelta(days=1)

        creados = WorkShift.objects.bulk_create(nuevos)
        self.ids["WorkShift"] = [turno.id for turno in creados]

    # ---------------------------- Gastos ----------------------------

    def cargar_gastos(self):
        con_gastos = {p.replace(day=1) for p in Expense.objects.values_list("period", flat=True)}

        for mes in range(1, 12):
            periodo = date(ANIO, mes, 1)
            if periodo in con_gastos:
                continue
            for categoria, descripcion, importe, aumento, medio in GASTOS:
                pagado = mes <= 10
                self.registrar(Expense.objects.create(
                    period=periodo, category=categoria, description=descripcion,
                    amount=centavos(importe * (1 + aumento) ** (mes - 1)),
                    observation=MARCA, payment_method=medio,
                    is_paid=pagado, paid_at=date(ANIO, mes, 10) if pagado else None,
                ))

    # ---------------------------- Préstamos ----------------------------

    def cobrar_cuotas(self, prestamo, por_sueldo):
        """Las cuotas vencidas hasta noviembre se cobran; las de sueldo se reflejan como descuento."""
        for cuota in prestamo.installments.order_by("number"):
            if cuota.period > ULTIMO_COBRADO:
                break
            cuota.paid_amount = cuota.expected_amount
            cuota.status = LoanInstallment.Status.PAID
            cuota.payment_date = cuota.period.replace(day=10)
            cuota.payment_method = (
                LoanInstallment.PaymentMethod.SALARY if por_sueldo else LoanInstallment.PaymentMethod.TRANSFER)
            cuota.save(update_fields=["paid_amount", "status", "payment_date", "payment_method"])

            if por_sueldo:
                # Solo sobre sueldos de esta carga: los registros del usuario no se tocan.
                sueldo = Salary.objects.filter(
                    employee_id=prestamo.employee_id, periodo=cuota.period, id__in=self.sueldos_cargados).first()
                if sueldo and sueldo.importe_recibo - sueldo.descuentos_total >= cuota.expected_amount:
                    self.registrar(SalaryDiscount.objects.create(
                        salary=sueldo, importe=cuota.expected_amount,
                        descripcion=f"Cuota {cuota.number}/{prestamo.installment_count} préstamo",
                    ))
        prestamo.refresh_status()

    def cargar_prestamos(self):
        activos = [e for e in self.empleados if e.activo]

        for indice, importe, cuotas, mes, in PRESTAMOS_EMPLEADOS:
            empleado = activos[indice % len(activos)]
            entrega = date(ANIO, mes, 5)
            if empleado.fecha_ingreso and empleado.fecha_ingreso > entrega:
                continue
            prestamo = self.registrar(Loan.objects.create(
                person_type=Loan.PersonType.EMPLOYEE, employee=empleado, total_amount=importe,
                delivery_date=entrega, first_installment_period=add_months(entrega.replace(day=1), 1),
                installment_count=cuotas, delivery_method=Loan.DeliveryMethod.TRANSFER, notes=MARCA,
            ))
            create_installments(prestamo)
            self.cobrar_cuotas(prestamo, por_sueldo=True)

        for nombre, importe, cuotas, mes, medio, anulado in PRESTAMOS_EXTERNOS:
            entrega = date(ANIO, mes, 12)
            prestamo = self.registrar(Loan.objects.create(
                person_type=Loan.PersonType.EXTERNAL, external_name=nombre, total_amount=importe,
                delivery_date=entrega, first_installment_period=add_months(entrega.replace(day=1), 1),
                installment_count=cuotas, delivery_method=medio, notes=MARCA,
                status=Loan.Status.CANCELLED if anulado else Loan.Status.ACTIVE,
            ))
            create_installments(prestamo)
            if not anulado:
                self.cobrar_cuotas(prestamo, por_sueldo=False)

    # ---------------------------- Reintegros de IVA ----------------------------

    def cargar_reintegros(self):
        por_apellido = {e.apellido: e for e in self.empleados}
        beneficiarios = list(VatBeneficiary.objects.order_by("id"))

        for nombre, apellido, medio, empleado in BENEFICIARIOS_IVA:
            if VatBeneficiary.objects.filter(nombre=nombre, apellido=apellido).exists():
                continue
            beneficiarios.append(self.registrar(VatBeneficiary.objects.create(
                nombre=nombre, apellido=apellido, delivery_method=medio,
                employee=por_apellido.get(empleado) if empleado else None,
            )))

        # Un detalle por beneficiario y mes, salvo donde el usuario ya cargó.
        existentes = set(VatRefundDetail.objects.values_list("beneficiary_id", "period"))
        for orden, beneficiario in enumerate(beneficiarios):
            base = Decimal(60000 + 15000 * (orden % 5))
            for mes in range(1, 12):
                periodo = date(ANIO, mes, 1)
                if (beneficiario.id, periodo) in existentes or self.rng.random() < 0.15:
                    continue
                self.registrar(VatRefundDetail.objects.create(
                    beneficiary=beneficiario, period=periodo, observation=MARCA,
                    amount=centavos(base * Decimal("1.025") ** (mes - 1) * Decimal(self.rng.uniform(0.85, 1.15))),
                ))

    # ---------------------------- Deshacer ----------------------------

    def deshacer(self):
        if not MANIFIESTO.exists():
            raise CommandError("No hay carga registrada para deshacer.")

        datos = json.loads(MANIFIESTO.read_text())["ids"]
        modelos = {
            "Loan": Loan, "VatRefundDetail": VatRefundDetail, "VatBeneficiary": VatBeneficiary,
            "WorkShift": WorkShift, "VacationRequest": VacationRequest, "VacationBalance": VacationBalance,
            "SalaryDiscount": SalaryDiscount, "SalaryAdditional": SalaryAdditional, "Salary": Salary,
            "Expense": Expense, "User": get_user_model(), "PermissionGroup": PermissionGroup,
        }
        with transaction.atomic():
            for nombre, modelo in modelos.items():
                manager = getattr(modelo, "_base_manager", modelo.objects)
                borrados, _ = manager.filter(id__in=datos.get(nombre, [])).delete()
                self.stdout.write(f"{nombre}: {borrados} registro(s) borrados")
        MANIFIESTO.unlink()
        self.stdout.write(self.style.SUCCESS("Carga deshecha."))
