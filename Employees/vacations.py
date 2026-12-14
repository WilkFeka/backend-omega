"""
CU-001-005 Consultar solicitud vacaciones
CU-001-005-001 Aceptar/rechazar solicitud de vacaciones
RF-13: registrar, consultar, aprobar, rechazar y cancelar solicitudes,
actualizando el saldo de vacaciones cuando corresponde.
"""

from datetime import date

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Employee, VacationBalance, VacationRequest, WorkShift
from Users.permissions import requiere_seccion


Estado = VacationRequest.Estado


def parse_date(value):
    if value in (None, ""):
        return None

    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def user_label(user):
    if not user:
        return None

    return user.get_full_name() or user.username


def balance_to_dict(balance):
    return {
        "employee_id": balance.employee_id,
        "anio": balance.anio,
        "dias_asignados": balance.dias_asignados,
        "dias_tomados": balance.dias_tomados,
        "dias_disponibles": balance.dias_disponibles,
    }


def request_to_dict(item, include_balance=False):
    data = {
        "id": item.id,
        "employee": {
            "id": item.employee_id,
            "nombre": item.employee.nombre,
            "apellido": item.employee.apellido,
            "estado": item.employee.estado,
            "group": item.employee.group.nombre if item.employee.group_id else None,
        },
        "fecha_inicio": item.fecha_inicio,
        "fecha_fin": item.fecha_fin,
        "dias": item.dias,
        "estado": item.estado,
        "observaciones": item.observaciones,
        "motivo_rechazo": item.motivo_rechazo,
        "created_at": item.created_at,
        "created_by": user_label(item.created_by),
        "resolved_at": item.resolved_at,
        "resolved_by": user_label(item.resolved_by),
    }

    if include_balance:
        data["saldo"] = balance_to_dict(VacationBalance.consultar(item.employee, item.anio))

    return data


def base_queryset():
    return VacationRequest.objects.select_related(
        "employee", "employee__group", "created_by", "resolved_by"
    )


def bad_request(detail, errors=None):
    body = {"detail": detail}

    if errors:
        body["errors"] = errors

    return Response(body, status=status.HTTP_400_BAD_REQUEST)


def not_found():
    return Response(
        {"detail": "Solicitud de vacaciones no encontrada."},
        status=status.HTTP_404_NOT_FOUND
    )


def registrar_solicitud(employee, data, usuario):
    """
    Registra una solicitud PENDIENTE para el empleado.

    La usan el administrador (pestaña Vacaciones) y el propio empleado desde su
    portal. Devuelve (solicitud, errores).
    """
    errors = {}

    if not employee:
        errors["employee_id"] = "Seleccioná un empleado."
    elif not employee.activo:
        errors["employee_id"] = "El empleado está dado de baja."

    fecha_inicio = parse_date(data.get("fecha_inicio"))
    fecha_fin = parse_date(data.get("fecha_fin"))

    if not fecha_inicio:
        errors["fecha_inicio"] = "Ingresá una fecha de inicio válida."

    if not fecha_fin:
        errors["fecha_fin"] = "Ingresá una fecha de finalización válida."

    if fecha_inicio and fecha_fin:
        if fecha_fin < fecha_inicio:
            errors["fecha_fin"] = "La fecha de finalización debe ser igual o posterior a la de inicio."
        elif VacationRequest.contar_dias(fecha_inicio, fecha_fin) > 60:
            errors["fecha_fin"] = "Una solicitud no puede superar los 60 días."

    if employee and fecha_inicio and employee.fecha_ingreso and fecha_inicio < employee.fecha_ingreso:
        errors["fecha_inicio"] = "Las vacaciones no pueden comenzar antes de la fecha de ingreso."

    if not errors and VacationRequest.superpuestas(employee, fecha_inicio, fecha_fin).exists():
        errors["fecha_inicio"] = "Ya hay una solicitud pendiente o aprobada en esas fechas."

    if errors:
        return None, errors

    item = VacationRequest.objects.create(
        employee=employee,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        dias=VacationRequest.contar_dias(fecha_inicio, fecha_fin),
        observaciones=str(data.get("observaciones") or "").strip(),
        created_by=usuario,
    )

    return item, {}


# ====================== SOLICITUDES ======================
# GET  /api/vacaciones/?estado=&employee=&anio=
# POST /api/vacaciones/

class VacationRequestListCreateAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def get(self, request):
        queryset = base_queryset()
        params = request.query_params

        if params.get("estado"):
            queryset = queryset.filter(estado=params["estado"].upper())

        if params.get("employee"):
            queryset = queryset.filter(employee_id=params["employee"])

        if params.get("anio"):
            try:
                anio = int(params["anio"])
            except ValueError:
                return bad_request("Año inválido.")

            queryset = queryset.filter(
                Q(fecha_inicio__year=anio) | Q(fecha_fin__year=anio)
            )

        data = [request_to_dict(item) for item in queryset]

        counts = {value: 0 for value in Estado.values}

        for item in data:
            counts[item["estado"]] += 1

        return Response({
            "count": len(data),
            "counts": counts,
            "requests": data,
        })

    def post(self, request):
        employee = Employee.objects.filter(id=request.data.get("employee_id") or 0).first()

        item, errors = registrar_solicitud(employee, request.data, request.user)

        if errors:
            return bad_request("Revisá los campos marcados.", errors)

        return Response(
            request_to_dict(base_queryset().get(id=item.id), include_balance=True),
            status=status.HTTP_201_CREATED
        )


# ====================== DETALLE ======================
# GET /api/vacaciones/<id>/

class VacationRequestDetailAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def get(self, request, request_id):
        item = base_queryset().filter(id=request_id).first()

        if not item:
            return not_found()

        return Response(request_to_dict(item, include_balance=True))


# ====================== RESOLUCIÓN ======================
# POST /api/vacaciones/<id>/aprobar/
# POST /api/vacaciones/<id>/rechazar/   { motivo }
# POST /api/vacaciones/<id>/cancelar/

class VacationRequestActionAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    ACTIONS = ("aprobar", "rechazar", "cancelar")

    def post(self, request, request_id, action):
        if action not in self.ACTIONS:
            return Response({"detail": "Acción inválida."}, status=status.HTTP_404_NOT_FOUND)

        try:
            with transaction.atomic():
                item = (
                    VacationRequest.objects
                    .select_for_update()
                    .filter(id=request_id)
                    .first()
                )

                if not item:
                    return not_found()

                response = getattr(self, action)(request, item)

                if response is not None:
                    transaction.set_rollback(True)
                    return response

        except Exception:
            return Response(
                {"detail": "No se pudo registrar la decisión. La solicitud y el saldo no cambiaron."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        return Response(request_to_dict(base_queryset().get(id=item.id), include_balance=True))

    # Devuelven una respuesta de error, o None si la acción se aplicó.

    def aprobar(self, request, item):
        if item.estado != Estado.PENDIENTE:
            return bad_request("Solo se pueden aprobar solicitudes pendientes.")

        if not item.employee.activo:
            return bad_request("El empleado está dado de baja.")

        if VacationRequest.superpuestas(item.employee, item.fecha_inicio, item.fecha_fin, excluir_id=item.id).filter(
            estado=Estado.APROBADA
        ).exists():
            return bad_request("El empleado ya tiene vacaciones aprobadas en esas fechas.")

        saldo = VacationBalance.para(item.employee, item.anio, bloquear=True)

        if saldo.dias_disponibles < item.dias:
            return bad_request(
                f"Saldo insuficiente: el empleado tiene {saldo.dias_disponibles} días disponibles "
                f"en {item.anio} y la solicitud es de {item.dias} días."
            )

        saldo.dias_tomados += item.dias
        saldo.save(update_fields=["dias_tomados", "updated_at"])

        # Durante las vacaciones el empleado no tiene horarios asignados.
        WorkShift.objects.filter(
            employee=item.employee,
            fecha__gte=item.fecha_inicio,
            fecha__lte=item.fecha_fin,
        ).delete()

        self.resolve(request, item, Estado.APROBADA)
        return None

    def rechazar(self, request, item):
        if item.estado != Estado.PENDIENTE:
            return bad_request("Solo se pueden rechazar solicitudes pendientes.")

        motivo = str(request.data.get("motivo") or "").strip()

        if not motivo:
            return bad_request("Ingresá el motivo del rechazo.", {"motivo": "El motivo es obligatorio."})

        item.motivo_rechazo = motivo
        self.resolve(request, item, Estado.RECHAZADA)
        return None

    def cancelar(self, request, item):
        if item.estado not in (Estado.PENDIENTE, Estado.APROBADA):
            return bad_request("Solo se pueden cancelar solicitudes pendientes o aprobadas.")

        if item.estado == Estado.APROBADA:
            saldo = VacationBalance.para(item.employee, item.anio, bloquear=True)
            saldo.dias_tomados = max(saldo.dias_tomados - item.dias, 0)
            saldo.save(update_fields=["dias_tomados", "updated_at"])

        self.resolve(request, item, Estado.CANCELADA)
        return None

    @staticmethod
    def resolve(request, item, estado):
        item.estado = estado
        item.resolved_by = request.user
        item.resolved_at = timezone.now()
        item.save()


# ====================== SALDOS ======================
# GET   /api/vacaciones/saldos/?anio=
# PATCH /api/vacaciones/saldos/<employee_id>/<anio>/   { dias_asignados }

class VacationBalanceListAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def get(self, request):
        try:
            anio = int(request.query_params.get("anio") or date.today().year)
        except ValueError:
            return bad_request("Año inválido.")

        employees = Employee.objects.filter(fecha_baja__isnull=True).order_by("apellido", "nombre")

        balances = []

        for employee in employees:
            balance = VacationBalance.consultar(employee, anio)
            balances.append({
                **balance_to_dict(balance),
                "employee": {"id": employee.id, "nombre": employee.nombre, "apellido": employee.apellido},
            })

        return Response({"anio": anio, "balances": balances})


class VacationBalanceDetailAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def patch(self, request, employee_id, anio):
        employee = Employee.objects.filter(id=employee_id).first()

        if not employee:
            return Response({"detail": "Empleado no encontrado."}, status=status.HTTP_404_NOT_FOUND)

        try:
            dias = int(request.data.get("dias_asignados"))
        except (TypeError, ValueError):
            return bad_request("Ingresá una cantidad de días válida.", {"dias_asignados": "Debe ser un número entero."})

        with transaction.atomic():
            balance = VacationBalance.para(employee, anio, bloquear=True)

            if dias < balance.dias_tomados or dias > 366:
                return bad_request(
                    f"Los días asignados deben estar entre {balance.dias_tomados} (ya tomados) y 366.",
                    {"dias_asignados": "Valor fuera de rango."}
                )

            balance.dias_asignados = dias
            balance.save(update_fields=["dias_asignados", "updated_at"])

        return Response(balance_to_dict(balance))
