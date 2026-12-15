"""
CU-002-009 Validar datos de liquidación.

Patrón de diseño: Chain of Responsibility ("ValidacionDeLiquidacion").

    Manejador             -> ReglaValidacion
    ManejarPeticion()     -> ReglaValidacion.validar(datos)        {final}
    sucesor               -> ReglaValidacion.siguiente
    ManejadorConcreto     -> ReglaObligatoriosYFormato   (pasos 1 y 2, flujo 1a-2a)
                             ReglaSinDuplicado           (paso 3, flujo 3a)
                             ReglaRelacionVigente        (paso 4, flujo 4a)
                             ReglaPeriodoHabilitado      (paso 5, flujo 5a)
    Cliente               -> ValidarLiquidacion

Una regla "maneja" la petición cuando la rechaza: si encuentra motivos, los
devuelve y la cadena se corta ahí; si no, le pasa los datos a la siguiente.
Si ninguna rechaza, la cadena devuelve una lista vacía (paso 6).

La lógica de pasar al sucesor está escrita una sola vez, en validar(). Las
reglas concretas solo redefinen verificar(), así que una regla nueva no puede
olvidarse de continuar la cadena.
"""

import json

from calendar import monthrange
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import final

from Employees.models import Employee

from .models import Salary, SalaryDocument, SalaryGarnishment, SalaryPeriod


MONEDAS = ("ARS", "USD")
TAMANIO_MAXIMO_ARCHIVO = 10 * 1024 * 1024
CERO = Decimal("0.00")


# =========================================================
# PARSEO DE CAMPOS (compartido con las vistas)
# =========================================================

def parse_period(value):
    if not value:
        today = date.today()
        return date(today.year, today.month, 1)

    try:
        if len(str(value)) == 7:
            parsed = datetime.strptime(str(value), "%Y-%m").date()
        else:
            parsed = datetime.strptime(str(value), "%Y-%m-%d").date()

        return date(parsed.year, parsed.month, 1)

    except ValueError:
        raise ValueError("El período debe tener formato YYYY-MM.")


def parse_decimal(value, field, default=CERO):
    if value in (None, ""):
        return default

    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{field} debe ser un número válido.")

    if not amount.is_finite():
        raise ValueError(f"{field} debe ser un número válido.")

    if amount < 0:
        raise ValueError(f"{field} no puede ser negativo.")

    if amount.as_tuple().exponent < -2:
        raise ValueError(f"{field} admite hasta 2 decimales.")

    if amount >= Decimal("1000000000000"):
        raise ValueError(f"{field} es demasiado grande.")

    return amount


def parse_positive_decimal(value, field):
    amount = parse_decimal(value, field)

    if amount <= 0:
        raise ValueError(f"{field} debe ser mayor a cero.")

    return amount


def parse_bool(value):
    if isinstance(value, bool):
        return value

    if value in (None, ""):
        return False

    if isinstance(value, (int, float)):
        return bool(value)

    return str(value).strip().lower() in ("true", "1", "si", "sí", "yes", "on")


def parse_optional_date(value, field):
    if value in (None, ""):
        return None

    if isinstance(value, date):
        return value

    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f"{field} debe tener formato AAAA-MM-DD.")


def validate_garnishment(data, current=None):
    """Valida un embargo o suspensión. Devuelve (datos_limpios, error)."""

    item_type = data.get("type", current.type if current else SalaryGarnishment.Type.GARNISHMENT)
    beneficiary_name = str(data.get("beneficiary_name", current.beneficiary_name if current else "") or "").strip()

    if item_type not in SalaryGarnishment.Type.values:
        return None, "Seleccioná un tipo válido."

    if not beneficiary_name:
        return None, "El destinatario es obligatorio."

    try:
        importe = parse_positive_decimal(data.get("importe", current.importe if current else None), "El importe")
    except ValueError as error:
        return None, str(error)

    transferred = parse_bool(data.get("transferred", current.transferred if current else False))

    try:
        transfer_date = parse_optional_date(
            data.get("transfer_date", current.transfer_date if current else None),
            "La fecha de transferencia"
        )
    except ValueError as error:
        return None, str(error)

    if transferred and not transfer_date:
        return None, "Indicá cuándo se realizó la transferencia."

    if not transferred:
        transfer_date = None

    def text(key):
        return str(data.get(key, getattr(current, key) if current else "") or "").strip()

    return {
        "type": item_type,
        "beneficiary_name": beneficiary_name,
        "beneficiary_document": text("beneficiary_document"),
        "payment_reference": text("payment_reference"),
        "bank_account": text("bank_account"),
        "importe": importe,
        "transferred": transferred,
        "transfer_date": transfer_date,
        "notes": text("notes"),
    }, None


# =========================================================
# PETICIÓN QUE RECORRE LA CADENA
# =========================================================

@dataclass
class Motivo:
    regla: str
    mensaje: str
    campo: str | None = None

    def to_dict(self):
        return {"regla": self.regla, "campo": self.campo, "mensaje": self.mensaje}


@dataclass
class DatosLiquidacion:
    """
    Lo que viaja por la cadena. `entrada` es lo que mandó el usuario; la
    primera regla completa los datos ya normalizados (empleado, período,
    campos, conceptos y archivos) para que las siguientes los usen.
    `actual` es la liquidación que se modifica, o None si es un alta.
    """

    entrada: dict
    archivos: list = field(default_factory=list)
    actual: Salary | None = None

    empleado: Employee | None = None
    periodo: date | None = None
    campos: dict = field(default_factory=dict)
    descuentos: list | None = None
    adicionales: list | None = None
    embargos: list | None = None

    @property
    def fin_periodo(self):
        ultimo_dia = monthrange(self.periodo.year, self.periodo.month)[1]
        return self.periodo.replace(day=ultimo_dia)


# =========================================================
# MANEJADOR
# =========================================================

class ReglaValidacion(ABC):

    nombre = "regla"

    def __init__(self):
        self.siguiente = None

    def enlazar(self, regla):
        """Fija el sucesor y lo devuelve, para encadenar las llamadas."""
        self.siguiente = regla
        return regla

    @final
    def validar(self, datos):
        motivos = self.verificar(datos)

        if motivos:
            return motivos

        if self.siguiente is not None:
            return self.siguiente.validar(datos)

        return []

    @abstractmethod
    def verificar(self, datos):
        """Devuelve los motivos de rechazo, o una lista vacía si la regla pasa."""

    def motivo(self, mensaje, campo=None):
        return Motivo(regla=self.nombre, mensaje=mensaje, campo=campo)


# =========================================================
# MANEJADORES CONCRETOS
# =========================================================

class ReglaObligatoriosYFormato(ReglaValidacion):
    """
    Pasos 1 y 2: campos obligatorios completos y con el tipo y formato
    correctos. Quedan en una sola regla porque comparten el flujo 1a-2a: se
    informan todos los campos a corregir juntos.
    """

    nombre = "obligatorios_y_formato"

    def verificar(self, datos):
        entrada = datos.entrada
        actual = datos.actual
        motivos = []

        def valor(clave, por_defecto=None):
            if clave in entrada:
                return entrada[clave]

            if actual is not None:
                return getattr(actual, clave)

            return por_defecto

        # --- Empleado y período (paso 1) ---
        if actual is not None:
            datos.empleado = actual.employee
        else:
            employee_id = entrada.get("employee_id")

            if employee_id in (None, ""):
                motivos.append(self.motivo("Seleccioná el empleado.", "employee_id"))
            else:
                datos.empleado = Employee.objects.filter(id=employee_id).first() if str(employee_id).isdigit() else None

                if datos.empleado is None:
                    motivos.append(self.motivo("El empleado no existe en la empresa.", "employee_id"))

        periodo_crudo = entrada.get("periodo") if "periodo" in entrada else (
            actual.periodo.strftime("%Y-%m") if actual else None
        )

        if not periodo_crudo:
            motivos.append(self.motivo("Seleccioná el período.", "periodo"))
        else:
            try:
                datos.periodo = parse_period(periodo_crudo)
            except ValueError as error:
                motivos.append(self.motivo(str(error), "periodo"))

        # --- Importes (paso 1 y 2) ---
        importe_recibo = valor("importe_recibo")

        if importe_recibo in (None, ""):
            motivos.append(self.motivo("Ingresá el importe del recibo.", "importe_recibo"))
        else:
            try:
                datos.campos["importe_recibo"] = parse_decimal(importe_recibo, "El importe del recibo")
            except ValueError as error:
                motivos.append(self.motivo(str(error), "importe_recibo"))

        try:
            datos.campos["ajuste_efectivo"] = parse_decimal(valor("ajuste_efectivo"), "El ajuste en efectivo")
        except ValueError as error:
            motivos.append(self.motivo(str(error), "ajuste_efectivo"))

        moneda = str(valor("moneda", "ARS") or "").strip().upper()

        if moneda not in MONEDAS:
            motivos.append(self.motivo("Seleccioná una moneda válida.", "moneda"))
        else:
            datos.campos["moneda"] = moneda

        # --- Fechas ---
        for clave, etiqueta in (
            ("fecha_pago_prevista", "La fecha prevista de pago"),
            ("fecha_entrega_recibo", "La fecha de entrega del recibo"),
        ):
            try:
                datos.campos[clave] = parse_optional_date(valor(clave), etiqueta)
            except ValueError as error:
                motivos.append(self.motivo(str(error), clave))

        # --- Seguimiento ---
        for clave in (
            "recibo_entregado",
            "recibo_firmado",
            "transferencia_realizada",
            "efectivo_entregado",
            "anulado",
        ):
            datos.campos[clave] = parse_bool(valor(clave, False))

        if datos.campos["recibo_firmado"] and not datos.campos["recibo_entregado"]:
            motivos.append(self.motivo(
                "Para marcar el recibo como firmado, primero tiene que estar entregado.",
                "recibo_firmado"
            ))

        datos.campos["observaciones"] = str(valor("observaciones", "") or "").strip()

        # --- Conceptos incorporados al formulario (CU-002-004 / 005) ---
        datos.descuentos = self._conceptos(entrada, "descuentos", "Descuento", motivos)
        datos.adicionales = self._conceptos(entrada, "adicionales", "Adicional", motivos)
        datos.embargos = self._embargos(entrada, motivos)

        if "importe_recibo" in datos.campos:
            if datos.descuentos is not None:
                total_descuentos = sum((item["importe"] for item in datos.descuentos), CERO)
            elif actual is not None:
                total_descuentos = actual.descuentos_total
            else:
                total_descuentos = CERO

            if total_descuentos > datos.campos["importe_recibo"]:
                motivos.append(self.motivo(
                    "Los descuentos no pueden superar el importe del recibo.",
                    "descuentos"
                ))

        # --- Documentación (CU-002-003, flujo 3a) ---
        for tipo, archivo in datos.archivos:
            if archivo.size > TAMANIO_MAXIMO_ARCHIVO:
                motivos.append(self.motivo(f"«{archivo.name}» supera los 10 MB.", "archivos"))

            if tipo == SalaryDocument.Tipo.COMPROBANTE and not archivo.name.lower().endswith(".pdf"):
                motivos.append(self.motivo("El comprobante de transferencia tiene que ser un PDF.", "comprobante"))

        return motivos

    def _conceptos(self, entrada, clave, etiqueta, motivos):
        if clave not in entrada:
            return None

        items = entrada.get(clave) or []

        if not isinstance(items, list):
            motivos.append(self.motivo(f"El listado de {clave} es inválido.", clave))
            return []

        limpios = []

        for indice, item in enumerate(items, start=1):
            item = item if isinstance(item, dict) else {}
            descripcion = str(item.get("descripcion", "") or "").strip()

            if not descripcion:
                motivos.append(self.motivo(f"{etiqueta} {indice}: la descripción es obligatoria.", clave))
                continue

            try:
                importe = parse_positive_decimal(item.get("importe"), f"{etiqueta} {indice}: el importe")
            except ValueError as error:
                motivos.append(self.motivo(str(error), clave))
                continue

            limpios.append({"descripcion": descripcion[:255], "importe": importe})

        return limpios

    def _embargos(self, entrada, motivos):
        if "embargos" not in entrada:
            return None

        items = entrada.get("embargos") or []

        if not isinstance(items, list):
            motivos.append(self.motivo("El listado de embargos es inválido.", "embargos"))
            return []

        limpios = []

        for indice, item in enumerate(items, start=1):
            datos, error = validate_garnishment(item if isinstance(item, dict) else {})

            if error:
                motivos.append(self.motivo(f"Obligación {indice}: {error}", "embargos"))
            else:
                limpios.append(datos)

        return limpios


class ReglaSinDuplicado(ReglaValidacion):
    """Paso 3: no puede haber otra liquidación del empleado en el período."""

    nombre = "sin_duplicado"

    def verificar(self, datos):
        excluir = datos.actual.id if datos.actual else None

        if Salary.existe(datos.empleado.id, datos.periodo, excluir_id=excluir):
            return [self.motivo(
                f"Ya existe una liquidación de {datos.empleado} para {datos.periodo:%m/%Y}.",
                "periodo"
            )]

        return []


class ReglaRelacionVigente(ReglaValidacion):
    """Paso 4: la relación laboral tiene que estar vigente durante el período."""

    nombre = "relacion_vigente"

    def verificar(self, datos):
        empleado = datos.empleado

        if empleado.vigente_en(datos.periodo, datos.fin_periodo):
            return []

        if empleado.fecha_ingreso and empleado.fecha_ingreso > datos.fin_periodo:
            mensaje = (
                f"{empleado} ingresó el {empleado.fecha_ingreso:%d/%m/%Y}: "
                f"no tiene relación laboral en {datos.periodo:%m/%Y}."
            )
        else:
            mensaje = (
                f"{empleado} fue dado de baja el {empleado.fecha_baja:%d/%m/%Y}: "
                f"no tiene relación laboral en {datos.periodo:%m/%Y}."
            )

        return [self.motivo(mensaje, "periodo")]


class ReglaPeriodoHabilitado(ReglaValidacion):
    """
    Paso 5: el período tiene que estar habilitado para liquidar. No puede
    estar cerrado ni ser posterior al mes siguiente al actual. Si se modifica
    una liquidación, su período original tampoco puede estar cerrado.
    """

    nombre = "periodo_habilitado"

    def verificar(self, datos):
        hoy = date.today()
        limite = date(hoy.year + (hoy.month // 12), hoy.month % 12 + 1, 1)

        if datos.periodo > limite:
            return [self.motivo(
                f"Todavía no se puede liquidar {datos.periodo:%m/%Y}: "
                f"el último período habilitado es {limite:%m/%Y}.",
                "periodo"
            )]

        periodos = {datos.periodo}

        if datos.actual is not None:
            periodos.add(datos.actual.periodo)

        for periodo in sorted(periodos):
            if SalaryPeriod.esta_cerrado(periodo):
                return [self.motivo(
                    f"El período {periodo:%m/%Y} está cerrado: no admite liquidaciones nuevas ni cambios.",
                    "periodo"
                )]

        return []


# =========================================================
# CLIENTE
# =========================================================

class ValidarLiquidacion:
    """
    Arma la cadena con el orden de CU-002-009 y le pasa los datos a la primera
    regla. Quien pide la validación (RegistrarLiquidacion) no conoce las reglas.
    """

    def __init__(self):
        self.primera = self.armarCadena()

    def armarCadena(self):
        primera = ReglaObligatoriosYFormato()

        (
            primera
            .enlazar(ReglaSinDuplicado())
            .enlazar(ReglaRelacionVigente())
            .enlazar(ReglaPeriodoHabilitado())
        )

        return primera

    def validar(self, datos):
        return self.primera.validar(datos)


def leer_entrada(request):
    """
    Acepta JSON o multipart. En multipart los datos vienen como texto JSON en
    el campo `datos` y los archivos en `comprobante` y `archivos`.
    """

    archivos = []

    if request.content_type and request.content_type.startswith("multipart/"):
        try:
            entrada = json.loads(request.data.get("datos") or "{}")
        except (TypeError, ValueError):
            raise ValueError("Los datos de la liquidación son inválidos.")

        comprobante = request.FILES.get("comprobante")

        if comprobante:
            archivos.append((SalaryDocument.Tipo.COMPROBANTE, comprobante))

        archivos.extend((SalaryDocument.Tipo.OTRO, item) for item in request.FILES.getlist("archivos"))
    else:
        entrada = dict(request.data)

    if not isinstance(entrada, dict):
        raise ValueError("Los datos de la liquidación son inválidos.")

    return entrada, archivos
