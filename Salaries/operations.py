"""
CU-002 Liquidar sueldos: cálculo y registro de liquidaciones.

    RegistrarLiquidacion.ejecutar(usuario, datos)
        1. ValidarLiquidacion.validar(datos)   -> CU-002-009 (Chain of Responsibility)
        2. CalcularImportes.calcular(...)      -> CU-002-008
        3. guardar en una transacción          -> CU-002-007 (sin registros parciales)

RegistrarLiquidacion no conoce las reglas de validación: solo le pide la
validación a ValidarLiquidacion y recibe una lista de motivos.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.db import DatabaseError, transaction

from .models import (
    Salary,
    SalaryAdditional,
    SalaryDiscount,
    SalaryDocument,
    SalaryGarnishment,
)
from .validation import DatosLiquidacion, ValidarLiquidacion


CERO = Decimal("0.00")


# =========================================================
# ERRORES DE DOMINIO
# =========================================================

class LiquidacionRechazada(Exception):
    """La cadena de validación encontró motivos (flujo 6a)."""

    def __init__(self, motivos):
        super().__init__(motivos[0].mensaje if motivos else "La liquidación no es válida.")
        self.motivos = motivos

    @property
    def regla(self):
        return self.motivos[0].regla if self.motivos else None

    def to_dict(self):
        errores = {}

        for motivo in self.motivos:
            if motivo.campo and motivo.campo not in errores:
                errores[motivo.campo] = motivo.mensaje

        return {
            "detail": str(self),
            "regla": self.regla,
            "motivos": [motivo.to_dict() for motivo in self.motivos],
            "errors": errores,
        }


class OperacionNoCompletada(Exception):
    """Falló el guardado: se revirtió todo y no quedaron registros parciales (flujo 8a)."""


# =========================================================
# CU-002-008 CALCULAR IMPORTES A PAGAR
# =========================================================

@dataclass(frozen=True)
class Importes:
    importe_recibo: Decimal
    ajuste_efectivo: Decimal
    total_adicionales: Decimal
    total_descuentos: Decimal
    total_embargos: Decimal
    moneda: str

    @property
    def transferencia(self):
        return self.importe_recibo - self.total_descuentos

    @property
    def importe_final(self):
        return (
            self.importe_recibo
            + self.ajuste_efectivo
            + self.total_adicionales
            - self.total_descuentos
        )

    @property
    def salida_empresa(self):
        return self.importe_final + self.total_embargos

    def to_dict(self):
        return {
            "moneda": self.moneda,
            "importe_recibo": str(self.importe_recibo),
            "ajuste_efectivo": str(self.ajuste_efectivo),
            "total_adicionales": str(self.total_adicionales),
            "total_descuentos": str(self.total_descuentos),
            "transferencia": str(self.transferencia),
            "importe_final": str(self.importe_final),
            "total_embargos": str(self.total_embargos),
            "salida_empresa": str(self.salida_empresa),
        }


class CalcularImportes:
    """
    Importe final = importe del recibo + ajuste en efectivo
                    + total de adicionales - total de descuentos.

    Los embargos no se descuentan otra vez: ya están contemplados en el
    importe del recibo. Se informan aparte, como salida de la empresa.
    """

    @staticmethod
    def calcular(importe_recibo, ajuste_efectivo, adicionales=(), descuentos=(), embargos=(), moneda="ARS"):
        return Importes(
            importe_recibo=importe_recibo or CERO,
            ajuste_efectivo=ajuste_efectivo or CERO,
            total_adicionales=sum((item["importe"] for item in adicionales), CERO),
            total_descuentos=sum((item["importe"] for item in descuentos), CERO),
            total_embargos=sum((item["importe"] for item in embargos), CERO),
            moneda=moneda,
        )

    @classmethod
    def de_liquidacion(cls, salary):
        return cls.calcular(
            salary.importe_recibo,
            salary.ajuste_efectivo,
            adicionales=[{"importe": item.importe} for item in salary.additionals.all()],
            descuentos=[{"importe": item.importe} for item in salary.discounts.all()],
            embargos=[{"importe": item.importe} for item in salary.garnishments.all()],
            moneda=salary.moneda,
        )


# =========================================================
# CU-002-007 REGISTRAR LIQUIDACIÓN
# =========================================================

class RegistrarLiquidacion:

    def __init__(self, validador=None):
        self.validador = validador or ValidarLiquidacion()

    def ejecutar(self, usuario, entrada, archivos=()):
        datos = DatosLiquidacion(entrada=entrada, archivos=list(archivos))

        motivos = self.validador.validar(datos)

        if motivos:
            raise LiquidacionRechazada(motivos)

        importes = CalcularImportes.calcular(
            datos.campos["importe_recibo"],
            datos.campos["ajuste_efectivo"],
            adicionales=datos.adicionales or [],
            descuentos=datos.descuentos or [],
            embargos=datos.embargos or [],
            moneda=datos.campos["moneda"],
        )

        documentos = []

        try:
            with transaction.atomic():
                salary = Salary.objects.create(
                    employee=datos.empleado,
                    periodo=datos.periodo,
                    **datos.campos,
                )
                self._vincular_informacion(salary, datos, documentos)

        except (DatabaseError, OSError) as error:
            # La base se revierte sola; los archivos ya escritos se borran a mano.
            for documento in documentos:
                documento.file.delete(save=False)

            raise OperacionNoCompletada("No se pudo registrar la liquidación. Volvé a intentarlo.") from error

        return salary, importes

    @staticmethod
    def _vincular_informacion(salary, datos, documentos):
        """Paso 2 de CU-002-007: descuentos, adicionales, embargos y documentos."""

        SalaryDiscount.objects.bulk_create(
            SalaryDiscount(salary=salary, **item) for item in datos.descuentos or []
        )
        SalaryAdditional.objects.bulk_create(
            SalaryAdditional(salary=salary, **item) for item in datos.adicionales or []
        )
        SalaryGarnishment.objects.bulk_create(
            SalaryGarnishment(salary=salary, **item) for item in datos.embargos or []
        )

        for tipo, archivo in datos.archivos:
            documento = SalaryDocument(
                salary=salary,
                tipo=tipo,
                original_name=archivo.name[:255],
                content_type=getattr(archivo, "content_type", "") or "",
                size=archivo.size,
            )
            documentos.append(documento)
            documento.file.save(archivo.name, archivo, save=False)
            documento.save()


class ModificarLiquidacion:
    """Misma cadena de validación para los cambios (la regla de duplicado excluye a la propia liquidación)."""

    def __init__(self, validador=None):
        self.validador = validador or ValidarLiquidacion()

    def ejecutar(self, usuario, salary, entrada):
        datos = DatosLiquidacion(entrada=entrada, actual=salary)

        motivos = self.validador.validar(datos)

        if motivos:
            raise LiquidacionRechazada(motivos)

        try:
            with transaction.atomic():
                salary.periodo = datos.periodo

                for campo, valor in datos.campos.items():
                    setattr(salary, campo, valor)

                salary.save()

        except DatabaseError as error:
            raise OperacionNoCompletada("No se pudo actualizar la liquidación. Volvé a intentarlo.") from error

        return salary


def guardar_documento(salary, tipo, archivo):
    return SalaryDocument.objects.create(
        salary=salary,
        tipo=tipo,
        file=archivo,
        original_name=archivo.name[:255],
        content_type=getattr(archivo, "content_type", "") or "",
        size=archivo.size,
    )
