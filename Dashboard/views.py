"""
CU-003 Consultar dashboard histórico: endpoints.

    GET /api/dashboard/                      histórico por rubro + KPI (CU-003-001..006)
    GET /api/dashboard/opciones/             empleados, grupos y cargos para filtrar
    GET /api/dashboard/desglose/             desglose de una variación (CU-003-005-001)
    GET /api/dashboard/movimientos/          registros de un total (CU-003-007)
    GET /api/dashboard/comprobantes/<r>/<id>/ ver un comprobante (CU-003-007-001)
    GET /api/dashboard/exportar/             informe PDF o XLSX (CU-003-008)
"""

import traceback

from datetime import datetime
from decimal import Decimal

from django.http import FileResponse, HttpResponse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from Employees.models import Employee, EmployeeGroup, EmployeePosition
from Expenses.models import ExpenseAttachment
from Salaries.models import SalaryDocument
from Users.permissions import requiere_seccion

from .composite import GrupoImportes
from .exporters import exportar_pdf, exportar_xlsx, formato_periodo
from .services import (
    RUBROS_POR_CLAVE,
    FiltrosDashboard,
    construir_dashboard,
    desglose,
    mes_anterior,
    registros_del_rubro,
)


def a_json(valor):
    """Los importes viajan como texto, igual que en el resto de la API."""
    if isinstance(valor, Decimal):
        return str(valor.quantize(Decimal("0.01")))
    if isinstance(valor, dict):
        return {clave: a_json(item) for clave, item in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [a_json(item) for item in valor]
    return valor


def error(mensaje, codigo=status.HTTP_400_BAD_REQUEST):
    return Response({"detail": mensaje}, status=codigo)


def leer_periodo(valor, nombre="período"):
    try:
        return datetime.strptime(str(valor), "%Y-%m").date()
    except (TypeError, ValueError):
        raise ValueError(f"El {nombre} debe tener formato AAAA-MM.")


def leer_rubro(params):
    clave = params.get("rubro")

    if clave not in RUBROS_POR_CLAVE:
        raise ValueError("Seleccioná un rubro válido.")

    return clave


def descripcion_filtros(filtros):
    partes = []

    if filtros.empleado is not None:
        empleado = Employee.objects.filter(id=filtros.empleado).first()
        partes.append(f"Empleado: {empleado.apellido}, {empleado.nombre}" if empleado else "Empleado inexistente")
    if filtros.grupo is not None:
        grupo = EmployeeGroup.objects.filter(id=filtros.grupo).first()
        partes.append(f"Grupo: {grupo.nombre if grupo else '-'}")
    if filtros.cargo is not None:
        cargo = EmployeePosition.objects.filter(id=filtros.cargo).first()
        partes.append(f"Cargo: {cargo.nombre if cargo else '-'}")

    return partes


class DashboardView(APIView):
    permission_classes = [requiere_seccion("dashboard")]

    def filtros(self, request):
        return FiltrosDashboard.desde_parametros(request.query_params)


class DashboardAPIView(DashboardView):

    def get(self, request):
        try:
            filtros = self.filtros(request)
        except ValueError as exc:
            return error(str(exc))

        informe, _ = construir_dashboard(filtros)
        informe["filtros_descripcion"] = descripcion_filtros(filtros)
        return Response(a_json(informe))


class DashboardOptionsAPIView(DashboardView):

    def get(self, request):
        return Response({
            "empleados": [
                {"id": item.id, "nombre": f"{item.apellido}, {item.nombre}", "activo": item.fecha_baja is None}
                for item in Employee.objects.order_by("apellido", "nombre")
            ],
            "grupos": [{"id": item.id, "nombre": item.nombre} for item in EmployeeGroup.objects.order_by("nombre")],
            "cargos": [{"id": item.id, "nombre": item.nombre} for item in EmployeePosition.objects.order_by("nombre")],
        })


class DashboardBreakdownAPIView(DashboardView):
    """CU-003-005-001: recorre los hijos del grupo del rubro en ambos períodos."""

    def get(self, request):
        try:
            filtros = self.filtros(request)
            rubro = leer_rubro(request.query_params)
            periodo = leer_periodo(request.query_params.get("periodo"))
            anterior = (
                leer_periodo(request.query_params.get("anterior"), "período anterior")
                if request.query_params.get("anterior") else mes_anterior(periodo)
            )
        except ValueError as exc:
            return error(str(exc))

        try:
            componentes, total = desglose(filtros, rubro, periodo, anterior)
        except Exception:
            traceback.print_exc()
            return error("No se pudo cargar el desglose. Volvé a intentarlo.", status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(a_json({
            "rubro": rubro,
            "nombre": RUBROS_POR_CLAVE[rubro].nombre,
            "componente": RUBROS_POR_CLAVE[rubro].componente,
            "periodo": periodo.strftime("%Y-%m"),
            "anterior": anterior.strftime("%Y-%m"),
            "componentes": componentes,
            "total": total,
        }))


class DashboardMovementsAPIView(DashboardView):
    """CU-003-007: hojas que componen el total de un rubro en un período."""

    def get(self, request):
        try:
            filtros = self.filtros(request)
            rubro = leer_rubro(request.query_params)
            periodo = leer_periodo(request.query_params.get("periodo"))
        except ValueError as exc:
            return error(str(exc))

        try:
            grupo = registros_del_rubro(filtros, rubro, periodo)
        except Exception:
            traceback.print_exc()
            return error("No se pudo cargar el detalle. Volvé a intentarlo.", status.HTTP_500_INTERNAL_SERVER_ERROR)

        movimientos = []

        for registro in grupo.registros():
            importe = registro.importePorMoneda()
            moneda, valor = next(iter(importe.items()))
            movimientos.append({
                "id": registro.pk,
                "rubro": rubro,
                **registro.movimiento(),
                "moneda": moneda,
                "importe": valor,
                "comprobantes": registro.comprobantes(),
            })

        movimientos.sort(key=lambda item: (str(item["fecha"]), item["persona"], item["concepto"]))

        return Response(a_json({
            "rubro": rubro,
            "nombre": RUBROS_POR_CLAVE[rubro].nombre,
            "periodo": periodo.strftime("%Y-%m"),
            "total": grupo.importePorMoneda(),
            "movimientos": movimientos,
        }))


class DashboardReceiptAPIView(DashboardView):
    """CU-003-007-001: abre el comprobante en el navegador si el formato lo permite."""

    MODELOS = {"sueldos": SalaryDocument, "gastos": ExpenseAttachment}
    VISIBLES = ("application/pdf", "image/", "text/plain")

    def get(self, request, rubro, documento_id):
        modelo = self.MODELOS.get(rubro)
        item = modelo.objects.filter(id=documento_id).first() if modelo else None

        if not item:
            return error("El comprobante no existe.", status.HTTP_404_NOT_FOUND)

        try:
            archivo = item.file.open("rb")
        except OSError:
            return error("No se pudo acceder al comprobante.", status.HTTP_404_NOT_FOUND)

        visible = any((item.content_type or "").startswith(tipo) for tipo in self.VISIBLES)

        return FileResponse(
            archivo,
            as_attachment=not visible,  # flujo 5b: si no se puede ver, se descarga
            filename=item.original_name,
            content_type=item.content_type or "application/octet-stream",
        )


class DashboardExportAPIView(DashboardView):
    """CU-003-008: mismo informe que se ve en pantalla, con los filtros activos."""

    def get(self, request):
        formato = str(request.query_params.get("formato", "")).lower()

        if formato not in ("pdf", "xlsx"):
            return error("Seleccioná el formato: PDF o XLSX.")

        try:
            filtros = self.filtros(request)
        except ValueError as exc:
            return error(str(exc))

        informe, _ = construir_dashboard(filtros)
        informe = a_json(informe)

        if informe["sin_coincidencias"] or not any(rubro["con_datos"] for rubro in informe["rubros"]):
            return error("No hay información para exportar con los filtros activos.", status.HTTP_404_NOT_FOUND)

        errores = [rubro["nombre"] for rubro in informe["rubros"] if rubro["error"]]

        if errores:
            return error(
                f"La consulta está incompleta ({', '.join(errores)}). Volvé a intentarlo antes de exportar.",
                status.HTTP_409_CONFLICT,
            )

        periodos = informe["periodos"]
        filtros_texto = descripcion_filtros(filtros)
        sin_datos = [rubro["nombre"] for rubro in informe["rubros"] if not rubro["con_datos"]]
        encabezado = [
            f"Empresa: {getattr(request, 'tenant', None).name if getattr(request, 'tenant', None) else '-'}",
            f"Períodos: {formato_periodo(periodos[0])} a {formato_periodo(periodos[-1])}",
            "Filtros: " + ("; ".join(filtros_texto) if filtros_texto else "sin filtros (toda la empresa)"),
            "Importes por moneda, sin conversión. Las variaciones comparan el último período con datos y el anterior.",
        ]

        if sin_datos:
            encabezado.append("Sin datos para los filtros activos: " + ", ".join(sin_datos))

        try:
            if formato == "pdf":
                contenido, tipo = exportar_pdf(informe, encabezado), "application/pdf"
            else:
                contenido = exportar_xlsx(informe, encabezado)
                tipo = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        except Exception:
            traceback.print_exc()
            return error("No se pudo generar el archivo. Volvé a intentarlo.", status.HTTP_500_INTERNAL_SERVER_ERROR)

        respuesta = HttpResponse(contenido, content_type=tipo)
        respuesta["Content-Disposition"] = f'attachment; filename="dashboard-historico.{formato}"'
        return respuesta
