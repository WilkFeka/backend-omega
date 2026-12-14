"""
Operaciones transaccionales sobre empleados (CU-001-001, CU-001-002, CU-001-003).

Patrón de diseño: Template Method ("OperacionTransaccionalDeEmpleado").

    ClaseAbstracta        -> OperacionEmpleado
    MetodoPlantilla()     -> OperacionEmpleado.ejecutar(usuario, datos)   {leaf}
    OperacionPrimitiva()  -> aplicar(usuario, datos)    (abstracta)
    OperacionPrimitiva()  -> validar(datos)             (enganche, delega en ValidarDatos)
    ClaseConcreta         -> RegistrarEmpleado, ModificarEmpleado, DarDeBajaEmpleado
                             (+ ReincorporarEmpleado, agregada sin tocar el esqueleto)

El método plantilla fija siempre el mismo orden:

    1. validar los datos          -> si no son válidos, corta antes de abrir la transacción (flujo 7a)
    2. iniciar la transacción
    3. aplicar el cambio          -> si falla, revierte y el empleado queda como estaba (flujo 8a / 6a)
    4. confirmar la transacción

Las subclases solo deciden QUÉ validan y QUÉ aplican; nunca CÓMO se maneja
la transacción (RNF-15).
"""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from typing import final

from django.db import transaction

from .models import (
    Employee,
    EmployeeGroup,
    EmployeePosition,
    VacationBalance,
    VacationRequest,
    WorkShift,
)


# =========================================================
# ERRORES DE DOMINIO
# =========================================================

class DatosInvalidos(Exception):
    """Los datos no superaron la validación. `errores` indica campo -> motivo."""

    def __init__(self, errores, mensaje="Revisá los campos marcados."):
        super().__init__(mensaje)
        self.errores = errores
        self.mensaje = mensaje


class OperacionNoCompletada(Exception):
    """Falló el guardado: la transacción se revirtió y no hubo cambios."""


# =========================================================
# CU-001-001-001 VALIDAR DATOS
# =========================================================

@dataclass
class ResultadoValidacion:
    errores: dict = field(default_factory=dict)
    datos: dict = field(default_factory=dict)

    @property
    def es_valido(self):
        return not self.errores


class ValidarDatos:
    """
    Verifica obligatoriedad (paso 2) y tipo/formato (paso 3) de los datos de
    un empleado. Devuelve los datos normalizados listos para guardar, o los
    campos que deben corregirse (flujos 2a y 3a).
    """

    EDAD_MINIMA = 16

    PATRON_NOMBRE = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ' .-]+$")
    PATRON_TELEFONO = re.compile(r"^\+?[0-9\s()-]{6,20}$")
    PATRON_MATRICULA = re.compile(r"^[A-Za-z0-9./-]+$")

    LONGITUDES = {
        "nombre": 100,
        "apellido": 100,
        "direccion": 255,
        "matricula": 100,
        "gremio": 100,
        "telefono": 50,
    }

    def validar(self, datos, empleado=None):
        """
        `datos` son los valores recibidos del formulario. En una modificación
        (`empleado` presente) los campos no enviados conservan su valor actual.
        """
        datos = self._combinar_con_actuales(datos, empleado)
        errores = {}
        limpios = {}

        # ----- Texto -----
        for campo in ("nombre", "apellido", "direccion", "matricula", "gremio", "telefono"):
            valor = self._texto(datos.get(campo))

            if valor and len(valor) > self.LONGITUDES[campo]:
                errores[campo] = f"Admite hasta {self.LONGITUDES[campo]} caracteres."

            limpios[campo] = valor or None

        for campo, etiqueta in (("nombre", "El nombre"), ("apellido", "El apellido")):
            valor = limpios[campo]

            if not valor:
                errores[campo] = f"{etiqueta} es obligatorio."
            elif campo not in errores and not self.PATRON_NOMBRE.match(valor):
                errores[campo] = f"{etiqueta} solo puede contener letras, espacios, apóstrofos y guiones."

        if limpios["telefono"] and "telefono" not in errores and not self.PATRON_TELEFONO.match(limpios["telefono"]):
            errores["telefono"] = "Ingresá un teléfono válido (solo números, espacios, guiones o +)."

        if limpios["matricula"] and "matricula" not in errores:
            if not self.PATRON_MATRICULA.match(limpios["matricula"]):
                errores["matricula"] = "La matrícula solo admite letras, números, puntos, barras y guiones."
            elif self._matricula_repetida(limpios["matricula"], empleado):
                errores["matricula"] = "Ya existe otro empleado con esa matrícula."

        # ----- Fechas -----
        fecha_nacimiento, error = self._fecha(datos.get("fecha_nacimiento"), obligatoria=True)
        if error:
            errores["fecha_nacimiento"] = error

        fecha_ingreso, error = self._fecha(datos.get("fecha_ingreso"), obligatoria=False)
        if error:
            errores["fecha_ingreso"] = error

        hoy = date.today()

        if fecha_nacimiento and "fecha_nacimiento" not in errores:
            if fecha_nacimiento >= hoy:
                errores["fecha_nacimiento"] = "La fecha de nacimiento debe ser anterior a hoy."
            elif self._edad(fecha_nacimiento, hoy) < self.EDAD_MINIMA:
                errores["fecha_nacimiento"] = f"El empleado debe tener al menos {self.EDAD_MINIMA} años."
            elif self._edad(fecha_nacimiento, hoy) > 100:
                errores["fecha_nacimiento"] = "Revisá la fecha de nacimiento."

        if fecha_ingreso and fecha_nacimiento and not errores.get("fecha_ingreso") and not errores.get("fecha_nacimiento"):
            if self._edad(fecha_nacimiento, fecha_ingreso) < self.EDAD_MINIMA:
                errores["fecha_ingreso"] = (
                    f"A la fecha de ingreso el empleado debe tener al menos {self.EDAD_MINIMA} años."
                )

        if fecha_ingreso and empleado and empleado.fecha_baja and fecha_ingreso > empleado.fecha_baja:
            errores["fecha_ingreso"] = "La fecha de ingreso no puede ser posterior a la fecha de baja."

        limpios["fecha_nacimiento"] = fecha_nacimiento
        limpios["fecha_ingreso"] = fecha_ingreso

        # ----- Grupo y cargo -----
        limpios["group"], error = self._referencia(datos.get("group_id"), EmployeeGroup, "El grupo")
        if error:
            errores["group_id"] = error

        limpios["position"], error = self._referencia(datos.get("position_id"), EmployeePosition, "El cargo")
        if error:
            errores["position_id"] = error

        return ResultadoValidacion(errores=errores, datos=limpios)

    # ---------------- auxiliares ----------------

    @staticmethod
    def _combinar_con_actuales(datos, empleado):
        if not empleado:
            return dict(datos)

        actuales = {
            "nombre": empleado.nombre,
            "apellido": empleado.apellido,
            "direccion": empleado.direccion,
            "matricula": empleado.matricula,
            "gremio": empleado.gremio,
            "telefono": empleado.telefono,
            "fecha_nacimiento": empleado.fecha_nacimiento,
            "fecha_ingreso": empleado.fecha_ingreso,
            "group_id": empleado.group_id,
            "position_id": empleado.position_id,
        }

        actuales.update(datos)
        return actuales

    @staticmethod
    def _texto(valor):
        if valor is None:
            return ""
        return " ".join(str(valor).split())

    @staticmethod
    def _fecha(valor, obligatoria):
        if valor in (None, ""):
            return None, ("Este dato es obligatorio." if obligatoria else None)

        if isinstance(valor, date):
            return valor, None

        try:
            return date.fromisoformat(str(valor)[:10]), None
        except ValueError:
            return None, "Ingresá una fecha válida (AAAA-MM-DD)."

    @staticmethod
    def _edad(nacimiento, referencia):
        return referencia.year - nacimiento.year - (
            (referencia.month, referencia.day) < (nacimiento.month, nacimiento.day)
        )

    @staticmethod
    def _referencia(valor, modelo, etiqueta):
        if valor in (None, ""):
            return None, None

        try:
            identificador = int(valor)
        except (TypeError, ValueError):
            return None, f"{etiqueta} seleccionado no es válido."

        instancia = modelo.objects.filter(id=identificador).first()

        if not instancia:
            return None, f"{etiqueta} seleccionado no existe."

        return instancia, None

    @staticmethod
    def _matricula_repetida(matricula, empleado):
        queryset = Employee.objects.filter(matricula__iexact=matricula)

        if empleado:
            queryset = queryset.exclude(id=empleado.id)

        return queryset.exists()


# =========================================================
# TEMPLATE METHOD
# =========================================================

class OperacionEmpleado(ABC):
    """Clase abstracta: define el esqueleto común de toda operación sobre un empleado."""

    mensaje_error = "No se pudo completar la operación. Intentá nuevamente."

    def __init__(self, empleado=None):
        self.empleado = empleado
        self._transaccion = None

    # ---------------- método plantilla ----------------

    @final
    def ejecutar(self, usuario, datos):
        """
        Método plantilla ({leaf}): las subclases no lo redefinen.
        Devuelve el empleado resultante de la operación.
        """
        resultado = self.validar(datos)

        if not resultado.es_valido:
            raise DatosInvalidos(resultado.errores)

        self._iniciar_transaccion()

        try:
            empleado = self.aplicar(usuario, resultado.datos)
        except Exception as error:
            self._revertir_transaccion(error)
            raise OperacionNoCompletada(self.mensaje_error) from error

        self._confirmar_transaccion()

        return empleado

    # ---------------- operaciones primitivas ----------------

    def validar(self, datos):
        """Operación de enganche: por defecto valida los datos del legajo."""
        return ValidarDatos().validar(datos, empleado=self.empleado)

    @abstractmethod
    def aplicar(self, usuario, datos):
        """Aplica el cambio sobre el empleado. La define cada operación concreta."""

    # ---------------- manejo privado de la transacción ----------------

    def _iniciar_transaccion(self):
        self._transaccion = transaction.atomic()
        self._transaccion.__enter__()

    def _confirmar_transaccion(self):
        self._transaccion.__exit__(None, None, None)
        self._transaccion = None

    def _revertir_transaccion(self, error):
        self._transaccion.__exit__(type(error), error, error.__traceback__)
        self._transaccion = None


# =========================================================
# CLASES CONCRETAS
# =========================================================

class RegistrarEmpleado(OperacionEmpleado):
    """CU-001-001 Registrar empleado."""

    mensaje_error = "No se pudo registrar el empleado. Intentá nuevamente."

    def aplicar(self, usuario, datos):
        return Employee.crear(datos)


class ModificarEmpleado(OperacionEmpleado):
    """CU-001-002 Modificar empleado."""

    mensaje_error = "No se pudo guardar la modificación. Intentá nuevamente."

    def aplicar(self, usuario, datos):
        return self.empleado.actualizar(datos)


class DarDeBajaEmpleado(OperacionEmpleado):
    """
    CU-001-003 Baja empleado.

    Redefine el enganche validar(): no revisa el legajo sino la precondición
    del caso de uso (el empleado debe estar activo) y la fecha de baja.
    Al aplicar, además de registrar la baja, cancela las solicitudes de
    vacaciones posteriores y quita los horarios futuros: varios registros que
    deben actualizarse juntos dentro de la misma transacción.
    """

    mensaje_error = "No se pudo registrar la baja. El empleado mantiene su estado anterior."

    def validar(self, datos):
        errores = {}

        if not self.empleado.activo:
            errores["empleado"] = "El empleado ya se encuentra dado de baja."

        fecha_baja, error = ValidarDatos._fecha(datos.get("fecha_baja"), obligatoria=False)
        fecha_baja = fecha_baja or date.today()

        if error:
            errores["fecha_baja"] = error
        elif self.empleado.fecha_ingreso and fecha_baja < self.empleado.fecha_ingreso:
            errores["fecha_baja"] = "La fecha de baja no puede ser anterior a la fecha de ingreso."

        return ResultadoValidacion(errores=errores, datos={"fecha_baja": fecha_baja})

    def aplicar(self, usuario, datos):
        fecha_baja = datos["fecha_baja"]
        empleado = self.empleado.dar_de_baja(fecha_baja)

        solicitudes = VacationRequest.objects.select_for_update().filter(
            employee=empleado,
            fecha_inicio__gt=fecha_baja,
            estado__in=[VacationRequest.Estado.PENDIENTE, VacationRequest.Estado.APROBADA],
        )

        for solicitud in solicitudes:
            if solicitud.estado == VacationRequest.Estado.APROBADA:
                saldo = VacationBalance.para(empleado, solicitud.anio, bloquear=True)
                saldo.dias_tomados = max(saldo.dias_tomados - solicitud.dias, 0)
                saldo.save(update_fields=["dias_tomados", "updated_at"])

            solicitud.estado = VacationRequest.Estado.CANCELADA
            solicitud.observaciones = (solicitud.observaciones + "\nCancelada por baja del empleado.").strip()
            solicitud.save(update_fields=["estado", "observaciones", "updated_at"])

        WorkShift.objects.filter(employee=empleado, fecha__gt=fecha_baja).delete()

        return empleado


class ReincorporarEmpleado(OperacionEmpleado):
    """
    Reincorporación de un empleado dado de baja.

    Es el "cambio probable" que prevé el diseño: una operación nueva solo
    define qué valida y qué aplica, y hereda la transacción del esqueleto.
    """

    mensaje_error = "No se pudo reincorporar al empleado. Intentá nuevamente."

    def validar(self, datos):
        errores = {}

        if self.empleado.activo:
            errores["empleado"] = "El empleado ya se encuentra activo."

        return ResultadoValidacion(errores=errores)

    def aplicar(self, usuario, datos):
        return self.empleado.reincorporar()
