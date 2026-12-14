"""
Portal del empleado (RF-26).

Un usuario vinculado a un empleado consulta sus propios datos, su saldo de
vacaciones, sus solicitudes y sus horarios, y puede pedir vacaciones o
cancelar una solicitud que todavía está pendiente. Nunca ve datos de otros
empleados: todo se filtra por el empleado de su membresía.
"""

from datetime import date

from django.db import transaction
from django.utils import timezone

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from Users.permissions import membership_actual, requiere_seccion

from .models import VacationBalance, VacationRequest, WorkShift
from .schedules import approved_vacations, parse_month, shift_to_dict
from .vacations import bad_request, balance_to_dict, base_queryset, registrar_solicitud, request_to_dict


class PortalView(APIView):

    permission_classes = [requiere_seccion("portal")]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        membership = membership_actual(request)
        self.employee = membership.employee if membership else None

    def sin_empleado(self):
        return Response(
            {"detail": "Tu usuario no está vinculado a un empleado. Pedile al administrador que lo vincule."},
            status=status.HTTP_404_NOT_FOUND
        )


# GET /api/portal/

class PortalSummaryAPIView(PortalView):

    def get(self, request):
        employee = self.employee

        if not employee:
            return self.sin_empleado()

        anio = date.today().year
        solicitudes = base_queryset().filter(employee=employee).order_by("-fecha_inicio")

        return Response({
            "employee": {
                "id": employee.id,
                "nombre": employee.nombre,
                "apellido": employee.apellido,
                "matricula": employee.matricula,
                "gremio": employee.gremio,
                "estado": employee.estado,
                "fecha_ingreso": employee.fecha_ingreso,
                "group": employee.group.nombre if employee.group_id else None,
                "position": employee.position.nombre if employee.position_id else None,
            },
            "saldo": balance_to_dict(VacationBalance.consultar(employee, anio)),
            "solicitudes": [request_to_dict(item) for item in solicitudes],
        })


# GET /api/portal/horarios/?mes=YYYY-MM

class PortalScheduleAPIView(PortalView):

    def get(self, request):
        if not self.employee:
            return self.sin_empleado()

        first, last = parse_month(request.query_params.get("mes") or date.today().strftime("%Y-%m"))

        if not first:
            return bad_request("Mes inválido. Usá el formato AAAA-MM.")

        shifts = WorkShift.objects.filter(employee=self.employee, fecha__gte=first, fecha__lte=last).order_by("fecha")

        return Response({
            "mes": first.strftime("%Y-%m"),
            "shifts": [shift_to_dict(shift) for shift in shifts],
            "vacations": [
                {"id": item.id, "fecha_inicio": item.fecha_inicio, "fecha_fin": item.fecha_fin}
                for item in approved_vacations(first, last, [self.employee.id])
            ],
        })


# POST /api/portal/vacaciones/

class PortalVacationCreateAPIView(PortalView):

    def post(self, request):
        if not self.employee:
            return self.sin_empleado()

        item, errors = registrar_solicitud(self.employee, request.data, request.user)

        if errors:
            return bad_request("Revisá los campos marcados.", errors)

        return Response(request_to_dict(base_queryset().get(id=item.id)), status=status.HTTP_201_CREATED)


# POST /api/portal/vacaciones/<id>/cancelar/

class PortalVacationCancelAPIView(PortalView):

    def post(self, request, request_id):
        if not self.employee:
            return self.sin_empleado()

        with transaction.atomic():
            item = (
                VacationRequest.objects
                .select_for_update()
                .filter(id=request_id, employee=self.employee)
                .first()
            )

            if not item:
                return Response({"detail": "Solicitud no encontrada."}, status=status.HTTP_404_NOT_FOUND)

            # Una vez aprobada, solo el administrador puede cancelarla (devuelve saldo).
            if item.estado != VacationRequest.Estado.PENDIENTE:
                return bad_request("Solo podés cancelar solicitudes pendientes.")

            item.estado = VacationRequest.Estado.CANCELADA
            item.resolved_by = request.user
            item.resolved_at = timezone.now()
            item.save()

        return Response(request_to_dict(base_queryset().get(id=item.id)))
