import traceback
import pprint as pp

from datetime import date

from django.db import IntegrityError, models, transaction
from django.http import FileResponse, HttpResponse
from django.utils import timezone

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from rest_framework.views import APIView

from Employees.models import Employee
from Users.permissions import requiere_seccion

from .exporters import exportar_pdf, exportar_xlsx
from .models import (
    Salary,
    SalaryAdditional,
    SalaryDiscount,
    SalaryDocument,
    SalaryGarnishment,
    SalaryPeriod,
)
from .operations import (
    LiquidacionRechazada,
    ModificarLiquidacion,
    OperacionNoCompletada,
    RegistrarLiquidacion,
    guardar_documento,
)
from .validation import (
    TAMANIO_MAXIMO_ARCHIVO,
    leer_entrada,
    parse_decimal,
    parse_period,
    parse_positive_decimal,
    validate_garnishment,
)


# ====================== HELPERS ======================

def employee_to_dict(employee):
    return {
        "id": employee.id,
        "nombre": employee.nombre,
        "apellido": employee.apellido,
        "matricula": employee.matricula,
        "gremio": employee.gremio,
        "group": (
            {"id": employee.group_id, "nombre": employee.group.nombre}
            if employee.group_id else None
        )
    }


def discount_to_dict(discount):
    return {
        "id": discount.id,
        "descripcion": discount.descripcion,
        "importe": str(discount.importe)
    }


def additional_to_dict(additional):
    return {
        "id": additional.id,
        "descripcion": additional.descripcion,
        "importe": str(additional.importe)
    }


def garnishment_to_dict(item):
    return {"id": item.id, "type": item.type, "beneficiary_name": item.beneficiary_name, "beneficiary_document": item.beneficiary_document, "payment_reference": item.payment_reference, "bank_account": item.bank_account, "importe": str(item.importe), "transferred": item.transferred, "transfer_date": item.transfer_date, "notes": item.notes}


def document_to_dict(item):
    return {
        "id": item.id,
        "tipo": item.tipo,
        "nombre": item.original_name,
        "content_type": item.content_type,
        "size": item.size,
        "created_at": item.created_at,
    }


def period_to_dict(periodo):
    registro = SalaryPeriod.objects.filter(periodo=periodo).first()

    return {
        "periodo": periodo.strftime("%Y-%m"),
        "cerrado": bool(registro and registro.cerrado),
        "cerrado_at": registro.cerrado_at if registro and registro.cerrado else None,
        "cerrado_por": registro.cerrado_por if registro and registro.cerrado else "",
    }


def rechazo(error):
    """Respuesta del flujo 6a: los motivos de la regla que cortó la cadena."""
    codigo = status.HTTP_409_CONFLICT if error.regla == "sin_duplicado" else status.HTTP_400_BAD_REQUEST
    return Response(error.to_dict(), status=codigo)


def periodo_bloqueado(salary):
    """Los conceptos y documentos de un período cerrado no se pueden tocar."""
    if SalaryPeriod.esta_cerrado(salary.periodo):
        return Response(
            {"detail": f"El período {salary.periodo:%m/%Y} está cerrado: no admite cambios."},
            status=status.HTTP_409_CONFLICT
        )

    return None


def nombre_usuario(user):
    return (user.get_full_name() or user.get_username())[:150]


def salary_to_dict(salary, detail=False):
    data = {
        "id": salary.id,
        "employee": employee_to_dict(salary.employee),

        "periodo": salary.periodo.strftime("%Y-%m"),
        "fecha_liquidacion": salary.fecha_liquidacion,
        "fecha_pago_prevista": salary.fecha_pago_prevista,

        "importe_recibo": str(salary.importe_recibo),

        "descuentos_total": str(salary.descuentos_total),
        "adicionales_total": str(salary.adicionales_total),

        "transferencia_real": str(salary.transferencia_real),

        "ajuste_efectivo": str(salary.ajuste_efectivo),

        "efectivo": str(salary.efectivo),

        "sueldo_total": str(salary.sueldo_total),
        "importe_final": str(salary.sueldo_total),
        "garnishments_total": str(salary.garnishments_total),
        "pending_garnishments_total": str(salary.pending_garnishments_total),
        "transferred_garnishments_total": str(salary.transferred_garnishments_total),
        "company_total_outflow": str(salary.company_total_outflow),

        "estado": salary.estado,
        "moneda": salary.moneda,

        "recibo_entregado": salary.recibo_entregado,
        "fecha_entrega_recibo": salary.fecha_entrega_recibo,
        "recibo_firmado": salary.recibo_firmado,
        "transferencia_realizada": salary.transferencia_realizada,
        "efectivo_entregado": salary.efectivo_entregado,

        "observaciones": salary.observaciones,
        "anulado": salary.anulado,

        "created_at": salary.created_at,
        "updated_at": salary.updated_at
    }

    if detail:
        data["discounts"] = [
            discount_to_dict(discount)
            for discount in salary.discounts.all()
        ]
        data["additionals"] = [
            additional_to_dict(additional)
            for additional in salary.additionals.all()
        ]
        data["garnishments"] = [garnishment_to_dict(item) for item in salary.garnishments.all()]
        data["documents"] = [document_to_dict(item) for item in salary.documents.all()]

    return data


# ====================== SALARIES ======================

class SalaryListCreateAPIView(APIView):

    permission_classes = [requiere_seccion("sueldos")]

    def get(self, request):
        try:
            periodo = parse_period(request.query_params.get("periodo"))

        except ValueError as e:
            return Response(
                {"detail": str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )

        if periodo.month == 12:
            next_period = date(periodo.year + 1, 1, 1)
        else:
            next_period = date(periodo.year, periodo.month + 1, 1)

        # Mismo criterio que la validación (Employee.vigente_en): la relación laboral estuvo
        # vigente algún día del período. Se muestran también los que ya tienen liquidación.
        employees = Employee.objects.filter(
            (
                (models.Q(fecha_ingreso__isnull=True) | models.Q(fecha_ingreso__lt=next_period))
                & (models.Q(fecha_baja__isnull=True) | models.Q(fecha_baja__gte=periodo))
            )
            | models.Q(salaries__periodo=periodo)
        ).distinct().order_by("apellido", "nombre")

        salaries = Salary.objects.filter(
            periodo=periodo
        ).select_related(
            "employee",
            "employee__group"
        ).prefetch_related(
            "discounts",
            "additionals",
            "garnishments",
            "documents"
        )

        salaries_by_employee = {
            salary.employee_id: salary
            for salary in salaries
        }

        rows = []

        for employee in employees:
            salary = salaries_by_employee.get(employee.id)

            rows.append({
                "employee": employee_to_dict(employee),
                "salary": salary_to_dict(salary) if salary else None
            })

        return Response({
            "periodo": periodo.strftime("%Y-%m"),
            "estado_periodo": period_to_dict(periodo),
            "count": len(rows),
            "employees": rows
        })

    def post(self, request):
        """CU-002: valida (cadena), calcula y registra la liquidación en una transacción."""
        try:
            entrada, archivos = leer_entrada(request)
        except ValueError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)

        try:
            salary, importes = RegistrarLiquidacion().ejecutar(request.user, entrada, archivos)
        except LiquidacionRechazada as error:
            return rechazo(error)
        except OperacionNoCompletada as error:
            pp.pprint(traceback.format_exc())
            return Response({"detail": str(error)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        salary = SalaryDetailAPIView.get_salary(salary.id)
        data = salary_to_dict(salary, detail=True)
        data["importes"] = importes.to_dict()

        return Response(data, status=status.HTTP_201_CREATED)


# ====================== SALARY DETAIL ======================

class SalaryDetailAPIView(APIView):

    permission_classes = [requiere_seccion("sueldos")]

    @staticmethod
    def get_salary(salary_id):
        return Salary.objects.filter(
            id=salary_id
        ).select_related(
            "employee",
            "employee__group"
        ).prefetch_related(
            "discounts",
            "additionals",
            "garnishments",
            "documents"
        ).first()

    def get(self, request, salary_id):
        salary = self.get_salary(salary_id)

        if not salary:
            return Response(
                {"detail": "Liquidación no encontrada."},
                status=status.HTTP_404_NOT_FOUND
            )

        return Response(salary_to_dict(salary, detail=True))

    def patch(self, request, salary_id):
        salary = self.get_salary(salary_id)

        if not salary:
            return Response(
                {"detail": "Liquidación no encontrada."},
                status=status.HTTP_404_NOT_FOUND
            )

        try:
            ModificarLiquidacion().ejecutar(request.user, salary, dict(request.data))
        except LiquidacionRechazada as error:
            return rechazo(error)
        except OperacionNoCompletada as error:
            pp.pprint(traceback.format_exc())
            return Response({"detail": str(error)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        salary = self.get_salary(salary.id)

        return Response(salary_to_dict(salary, detail=True))

    def delete(self, request, salary_id):
        salary = self.get_salary(salary_id)

        if not salary:
            return Response(
                {"detail": "Liquidación no encontrada."},
                status=status.HTTP_404_NOT_FOUND
            )

        bloqueo = periodo_bloqueado(salary)

        if bloqueo:
            return bloqueo

        archivos = [item.file for item in salary.documents.all()]

        with transaction.atomic():
            salary.delete()

        for archivo in archivos:
            archivo.delete(save=False)

        return Response(status=status.HTTP_204_NO_CONTENT)


# ====================== EMPLOYEE SALARY ======================

class EmployeeSalaryAPIView(APIView):

    permission_classes = [requiere_seccion("sueldos")]

    def get(self, request, employee_id):
        employee = Employee.objects.filter(id=employee_id).first()

        if not employee:
            return Response(
                {"detail": "Empleado no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        try:
            periodo = parse_period(request.query_params.get("periodo"))

        except ValueError as e:
            return Response(
                {"detail": str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )

        salary = Salary.objects.filter(
            employee=employee,
            periodo=periodo
        ).prefetch_related(
            "discounts",
            "additionals",
            "garnishments",
            "documents"
        ).first()

        return Response({
            "employee": employee_to_dict(employee),
            "periodo": periodo.strftime("%Y-%m"),
            "estado_periodo": period_to_dict(periodo),
            "salary": salary_to_dict(salary, detail=True) if salary else None
        })


class PeriodoCerrado(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "El período está cerrado: no admite cambios."


class BloqueoPeriodoCerradoMixin:
    """Descuentos, adicionales, embargos y documentos de un período cerrado son de solo lectura."""

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)

        if request.method in SAFE_METHODS:
            return

        salary = Salary.objects.filter(id=kwargs.get("salary_id")).only("periodo").first()

        if salary and SalaryPeriod.esta_cerrado(salary.periodo):
            raise PeriodoCerrado(f"El período {salary.periodo:%m/%Y} está cerrado: no admite cambios.")


# ====================== DISCOUNTS ======================

class SalaryDiscountListCreateAPIView(BloqueoPeriodoCerradoMixin, APIView):

    permission_classes = [requiere_seccion("sueldos")]

    def get_salary(self, salary_id):
        return Salary.objects.filter(id=salary_id).prefetch_related(
            "discounts"
        ).first()

    def get(self, request, salary_id):
        salary = self.get_salary(salary_id)

        if not salary:
            return Response(
                {"detail": "Liquidación no encontrada."},
                status=status.HTTP_404_NOT_FOUND
            )

        return Response({
            "count": salary.discounts.count(),
            "discounts": [
                discount_to_dict(discount)
                for discount in salary.discounts.all()
            ]
        })

    def post(self, request, salary_id):
        salary = self.get_salary(salary_id)

        if not salary:
            return Response(
                {"detail": "Liquidación no encontrada."},
                status=status.HTTP_404_NOT_FOUND
            )

        data = request.data

        descripcion = str(data.get("descripcion", "")).strip()

        if not descripcion:
            return Response(
                {"detail": "La descripción es obligatoria."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            importe = parse_positive_decimal(
                data.get("importe"),
                "El importe"
            )

        except ValueError as e:
            return Response(
                {"detail": str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )

        if salary.descuentos_total + importe > salary.importe_recibo:
            return Response(
                {
                    "detail":
                    "Los descuentos no pueden superar el importe del recibo."
                },
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            discount = SalaryDiscount.objects.create(
                salary=salary,
                descripcion=descripcion,
                importe=importe
            )

        except IntegrityError:
            pp.pprint(traceback.format_exc())

            return Response(
                {"detail": "No se pudo crear el descuento."},
                status=status.HTTP_400_BAD_REQUEST
            )

        return Response(
            discount_to_dict(discount),
            status=status.HTTP_201_CREATED
        )


class SalaryDiscountDetailAPIView(BloqueoPeriodoCerradoMixin, APIView):

    permission_classes = [requiere_seccion("sueldos")]

    def get_discount(self, salary_id, discount_id):
        return SalaryDiscount.objects.filter(
            id=discount_id,
            salary_id=salary_id
        ).select_related(
            "salary"
        ).first()

    def patch(self, request, salary_id, discount_id):
        discount = self.get_discount(salary_id, discount_id)

        if not discount:
            return Response(
                {"detail": "Descuento no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        data = request.data

        if "descripcion" in data:
            descripcion = str(data["descripcion"]).strip()

            if not descripcion:
                return Response(
                    {"detail": "La descripción no puede estar vacía."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            discount.descripcion = descripcion

        if "importe" in data:
            try:
                importe = parse_positive_decimal(
                    data["importe"],
                    "El importe"
                )

            except ValueError as e:
                return Response(
                    {"detail": str(e)},
                    status=status.HTTP_400_BAD_REQUEST
                )

            otros_descuentos = discount.salary.descuentos_total - discount.importe

            if otros_descuentos + importe > discount.salary.importe_recibo:
                return Response(
                    {
                        "detail":
                        "Los descuentos no pueden superar el importe del recibo."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            discount.importe = importe

        discount.save()

        return Response(discount_to_dict(discount))

    def delete(self, request, salary_id, discount_id):
        discount = self.get_discount(salary_id, discount_id)

        if not discount:
            return Response(
                {"detail": "Descuento no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        discount.delete()

        return Response(status=status.HTTP_204_NO_CONTENT)


# ====================== ADDITIONALS ======================

class SalaryAdditionalListCreateAPIView(BloqueoPeriodoCerradoMixin, APIView):

    permission_classes = [requiere_seccion("sueldos")]

    def get_salary(self, salary_id):
        return Salary.objects.filter(id=salary_id).prefetch_related(
            "additionals"
        ).first()

    def get(self, request, salary_id):
        salary = self.get_salary(salary_id)

        if not salary:
            return Response(
                {"detail": "Liquidación no encontrada."},
                status=status.HTTP_404_NOT_FOUND
            )

        return Response({
            "count": salary.additionals.count(),
            "additionals": [
                additional_to_dict(additional)
                for additional in salary.additionals.all()
            ]
        })

    def post(self, request, salary_id):
        salary = self.get_salary(salary_id)

        if not salary:
            return Response(
                {"detail": "Liquidación no encontrada."},
                status=status.HTTP_404_NOT_FOUND
            )

        descripcion = str(request.data.get("descripcion", "")).strip()

        if not descripcion:
            return Response(
                {"detail": "La descripción es obligatoria."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            importe = parse_positive_decimal(
                request.data.get("importe"),
                "El importe"
            )
        except ValueError as e:
            return Response(
                {"detail": str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            additional = SalaryAdditional.objects.create(
                salary=salary,
                descripcion=descripcion,
                importe=importe
            )
        except IntegrityError:
            pp.pprint(traceback.format_exc())
            return Response(
                {"detail": "No se pudo crear el adicional."},
                status=status.HTTP_400_BAD_REQUEST
            )

        return Response(
            additional_to_dict(additional),
            status=status.HTTP_201_CREATED
        )


class SalaryAdditionalDetailAPIView(BloqueoPeriodoCerradoMixin, APIView):

    permission_classes = [requiere_seccion("sueldos")]

    def get_additional(self, salary_id, additional_id):
        return SalaryAdditional.objects.filter(
            id=additional_id,
            salary_id=salary_id
        ).first()

    def patch(self, request, salary_id, additional_id):
        additional = self.get_additional(salary_id, additional_id)

        if not additional:
            return Response(
                {"detail": "Adicional no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        if "descripcion" in request.data:
            descripcion = str(request.data["descripcion"]).strip()

            if not descripcion:
                return Response(
                    {"detail": "La descripción no puede estar vacía."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            additional.descripcion = descripcion

        if "importe" in request.data:
            try:
                additional.importe = parse_positive_decimal(
                    request.data["importe"],
                    "El importe"
                )
            except ValueError as e:
                return Response(
                    {"detail": str(e)},
                    status=status.HTTP_400_BAD_REQUEST
                )

        additional.save()
        return Response(additional_to_dict(additional))

    def delete(self, request, salary_id, additional_id):
        additional = self.get_additional(salary_id, additional_id)

        if not additional:
            return Response(
                {"detail": "Adicional no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        additional.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SalaryGarnishmentListCreateAPIView(BloqueoPeriodoCerradoMixin, APIView):
    permission_classes = [requiere_seccion("sueldos")]

    def get_salary(self, salary_id):
        return Salary.objects.filter(id=salary_id).prefetch_related("garnishments").first()

    def get(self, request, salary_id):
        salary = self.get_salary(salary_id)
        if not salary: return Response({"detail": "Liquidación no encontrada."}, status=404)
        return Response({"count": salary.garnishments.count(), "total": str(salary.garnishments_total), "garnishments": [garnishment_to_dict(item) for item in salary.garnishments.all()]})

    def post(self, request, salary_id):
        salary = self.get_salary(salary_id)
        if not salary: return Response({"detail": "Liquidación no encontrada."}, status=404)
        cleaned, error = validate_garnishment(request.data)
        if error: return Response({"detail": error}, status=400)
        item = SalaryGarnishment.objects.create(salary=salary, **cleaned)
        return Response(garnishment_to_dict(item), status=status.HTTP_201_CREATED)


class SalaryGarnishmentDetailAPIView(BloqueoPeriodoCerradoMixin, APIView):
    permission_classes = [requiere_seccion("sueldos")]

    def get_item(self, salary_id, garnishment_id):
        return SalaryGarnishment.objects.filter(id=garnishment_id, salary_id=salary_id).first()

    def patch(self, request, salary_id, garnishment_id):
        item = self.get_item(salary_id, garnishment_id)
        if not item: return Response({"detail": "Embargo o suspensión no encontrado."}, status=404)
        cleaned, error = validate_garnishment(request.data, item)
        if error: return Response({"detail": error}, status=400)
        for field, value in cleaned.items(): setattr(item, field, value)
        item.save()
        return Response(garnishment_to_dict(item))

    def delete(self, request, salary_id, garnishment_id):
        item = self.get_item(salary_id, garnishment_id)
        if not item: return Response({"detail": "Embargo o suspensión no encontrado."}, status=404)
        item.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ====================== DOCUMENTS (CU-002-003) ======================

class SalaryDocumentListCreateAPIView(BloqueoPeriodoCerradoMixin, APIView):
    permission_classes = [requiere_seccion("sueldos")]

    def post(self, request, salary_id):
        salary = Salary.objects.filter(id=salary_id).first()

        if not salary:
            return Response({"detail": "Liquidación no encontrada."}, status=status.HTTP_404_NOT_FOUND)

        tipo = request.data.get("tipo", SalaryDocument.Tipo.OTRO)
        archivos = request.FILES.getlist("archivos") or request.FILES.getlist("file")

        if tipo not in SalaryDocument.Tipo.values:
            return Response({"detail": "Seleccioná un tipo de documento válido."}, status=status.HTTP_400_BAD_REQUEST)

        if not archivos:
            return Response({"detail": "Seleccioná al menos un archivo."}, status=status.HTTP_400_BAD_REQUEST)

        for archivo in archivos:
            if archivo.size > TAMANIO_MAXIMO_ARCHIVO:
                return Response({"detail": f"«{archivo.name}» supera los 10 MB."}, status=status.HTTP_400_BAD_REQUEST)

            if tipo == SalaryDocument.Tipo.COMPROBANTE and not archivo.name.lower().endswith(".pdf"):
                return Response(
                    {"detail": "El comprobante de transferencia tiene que ser un PDF."},
                    status=status.HTTP_400_BAD_REQUEST
                )

        try:
            documentos = [guardar_documento(salary, tipo, archivo) for archivo in archivos]
        except OSError:
            pp.pprint(traceback.format_exc())
            return Response(
                {"detail": "No se pudo cargar el archivo. Volvé a intentarlo."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        return Response([document_to_dict(item) for item in documentos], status=status.HTTP_201_CREATED)


class SalaryDocumentDetailAPIView(BloqueoPeriodoCerradoMixin, APIView):
    permission_classes = [requiere_seccion("sueldos")]

    def get_item(self, salary_id, document_id):
        return SalaryDocument.objects.filter(id=document_id, salary_id=salary_id).first()

    def get(self, request, salary_id, document_id):
        item = self.get_item(salary_id, document_id)

        if not item:
            return Response({"detail": "Documento no encontrado."}, status=status.HTTP_404_NOT_FOUND)

        try:
            archivo = item.file.open("rb")
        except OSError:
            return Response({"detail": "El archivo no está disponible."}, status=status.HTTP_404_NOT_FOUND)

        return FileResponse(
            archivo,
            as_attachment=True,
            filename=item.original_name,
            content_type=item.content_type or "application/octet-stream"
        )

    def delete(self, request, salary_id, document_id):
        item = self.get_item(salary_id, document_id)

        if not item:
            return Response({"detail": "Documento no encontrado."}, status=status.HTTP_404_NOT_FOUND)

        archivo = item.file
        item.delete()
        archivo.delete(save=False)

        return Response(status=status.HTTP_204_NO_CONTENT)


# ====================== PERIODS (CU-002-009, paso 5) ======================

class SalaryPeriodAPIView(APIView):
    permission_classes = [requiere_seccion("sueldos")]

    def get(self, request, periodo):
        try:
            return Response(period_to_dict(parse_period(periodo)))
        except ValueError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)

    def post(self, request, periodo):
        """Cierra o reabre el período: {"cerrado": true|false}."""
        try:
            periodo = parse_period(periodo)
        except ValueError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)

        if "cerrado" not in request.data:
            return Response({"detail": "Indicá si el período se cierra o se reabre."}, status=status.HTTP_400_BAD_REQUEST)

        cerrado = str(request.data.get("cerrado")).lower() in ("true", "1")
        registro, _ = SalaryPeriod.objects.get_or_create(periodo=periodo)
        registro.cerrado = cerrado
        registro.cerrado_at = timezone.now() if cerrado else None
        registro.cerrado_por = nombre_usuario(request.user) if cerrado else ""
        registro.save()

        return Response(period_to_dict(periodo))


# ====================== EXPORT (CU-002-010) ======================

ESTADOS_TRANSFERENCIA = {"SI": "Realizada", "NO": "Pendiente"}


def filtrar_para_exportar(params):
    periodo = parse_period(params.get("periodo"))

    salaries = Salary.objects.filter(periodo=periodo).select_related(
        "employee", "employee__group"
    ).prefetch_related("discounts", "additionals", "garnishments").order_by(
        "employee__apellido", "employee__nombre"
    )

    if params.get("empleado"):
        salaries = salaries.filter(employee_id=params["empleado"]) if str(params["empleado"]).isdigit() else salaries.none()

    if params.get("grupo"):
        salaries = salaries.filter(employee__group_id=params["grupo"]) if str(params["grupo"]).isdigit() else salaries.none()

    if params.get("gremio") and params["gremio"] != "TODOS":
        salaries = salaries.filter(employee__gremio=params["gremio"])

    estado = params.get("estado", "TODOS")

    if estado == "LIQUIDADO":
        salaries = salaries.filter(anulado=False)
    elif estado == "ANULADO":
        salaries = salaries.filter(anulado=True)
    elif estado == "PENDIENTE":
        salaries = salaries.none()

    for clave, campo in (
        ("transferencia", "transferencia_realizada"),
        ("efectivo", "efectivo_entregado"),
        ("recibo", "recibo_entregado"),
    ):
        if params.get(clave) in ESTADOS_TRANSFERENCIA:
            salaries = salaries.filter(**{campo: params[clave] == "SI"})

    busqueda = str(params.get("busqueda", "")).strip()

    if busqueda:
        salaries = salaries.filter(
            models.Q(employee__nombre__icontains=busqueda)
            | models.Q(employee__apellido__icontains=busqueda)
            | models.Q(employee__gremio__icontains=busqueda)
        )

    return periodo, list(salaries)


class SalaryExportAPIView(APIView):
    permission_classes = [requiere_seccion("sueldos")]

    def get(self, request):
        formato = str(request.query_params.get("formato", "")).lower()

        if formato not in ("pdf", "xlsx"):
            return Response({"detail": "Seleccioná el formato: PDF o XLSX."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            periodo, salaries = filtrar_para_exportar(request.query_params)
        except ValueError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)

        if not salaries:
            return Response(
                {"detail": "No hay liquidaciones para exportar con el período y los filtros elegidos."},
                status=status.HTTP_404_NOT_FOUND
            )

        filas = []
        totales = {clave: 0 for clave in (
            "importe_recibo", "total_descuentos", "total_adicionales",
            "ajuste_efectivo", "importe_final", "total_embargos",
        )}

        for salary in salaries:
            fila = {
                "empleado": f"{salary.employee.apellido}, {salary.employee.nombre}",
                "gremio": salary.employee.gremio or "-",
                "grupo": salary.employee.group.nombre if salary.employee.group_id else "-",
                "estado": "Anulada" if salary.anulado else "Liquidada",
                "transferencia_estado": "Realizada" if salary.transferencia_realizada else "Pendiente",
                "importe_recibo": salary.importe_recibo,
                "total_descuentos": salary.descuentos_total,
                "total_adicionales": salary.adicionales_total,
                "ajuste_efectivo": salary.ajuste_efectivo,
                "importe_final": salary.sueldo_total,
                "total_embargos": salary.garnishments_total,
            }
            filas.append(fila)

            if not salary.anulado:
                for clave in totales:
                    totales[clave] += fila[clave]

        titulo = f"Resumen de liquidaciones {periodo:%m/%Y}"
        anuladas = sum(1 for salary in salaries if salary.anulado)
        subtitulo = f"{len(salaries)} liquidaciones" + (
            f" ({anuladas} anuladas, no suman en los totales)" if anuladas else ""
        )
        nombre = f"liquidaciones-{periodo:%Y-%m}.{formato}"

        try:
            if formato == "pdf":
                contenido = exportar_pdf(titulo, subtitulo, filas, totales)
                content_type = "application/pdf"
            else:
                contenido = exportar_xlsx(titulo, filas, totales)
                content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        except Exception:
            pp.pprint(traceback.format_exc())
            return Response(
                {"detail": "No se pudo generar el archivo. Volvé a intentarlo."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        response = HttpResponse(contenido, content_type=content_type)
        response["Content-Disposition"] = f'attachment; filename="{nombre}"'
        return response
