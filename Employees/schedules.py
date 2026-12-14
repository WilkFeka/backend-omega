"""
CU-001-006 Consultar horarios
CU-001-006-001 Asignar nuevos horarios (manual o aleatoria)
RF-25.
"""

import calendar
import random
from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Employee, VacationRequest, WorkShift
from Users.permissions import requiere_seccion


def parse_month(value):
    """'2026-12' -> (primer día, último día) del mes."""
    try:
        year, month = (int(part) for part in str(value).split("-")[:2])
        first = date(year, month, 1)
    except (TypeError, ValueError):
        return None, None

    return first, date(year, month, calendar.monthrange(year, month)[1])


def parse_time(value):
    try:
        hour, minute = (int(part) for part in str(value).split(":")[:2])
        return time(hour, minute)
    except (TypeError, ValueError):
        return None


def parse_hours(value):
    try:
        hours = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return None

    if hours < Decimal("0.5") or hours > Decimal("24"):
        return None

    return hours


def shift_to_dict(shift):
    return {
        "id": shift.id,
        "employee_id": shift.employee_id,
        "fecha": shift.fecha,
        "hora_inicio": shift.hora_inicio.strftime("%H:%M"),
        "hora_fin": shift.hora_fin.strftime("%H:%M"),
        "horas": shift.horas,
        "termina_al_dia_siguiente": shift.termina_al_dia_siguiente,
        "origen": shift.origen,
    }


def employee_to_dict(employee):
    return {
        "id": employee.id,
        "nombre": employee.nombre,
        "apellido": employee.apellido,
        "gremio": employee.gremio,
        "estado": employee.estado,
        "fecha_ingreso": employee.fecha_ingreso,
        "fecha_baja": employee.fecha_baja,
        "group": {"id": employee.group_id, "nombre": employee.group.nombre} if employee.group_id else None,
        "position": {"id": employee.position_id, "nombre": employee.position.nombre} if employee.position_id else None,
    }


def approved_vacations(first, last, employee_ids=None):
    queryset = VacationRequest.objects.filter(
        estado=VacationRequest.Estado.APROBADA,
        fecha_inicio__lte=last,
        fecha_fin__gte=first,
    )

    if employee_ids is not None:
        queryset = queryset.filter(employee_id__in=employee_ids)

    return queryset


def vacation_days_by_employee(vacations):
    days = {}

    for vacation in vacations:
        current = vacation.fecha_inicio

        while current <= vacation.fecha_fin:
            days.setdefault(vacation.employee_id, set()).add(current)
            current += timedelta(days=1)

    return days


def bad_request(detail, errors=None):
    body = {"detail": detail}

    if errors:
        body["errors"] = errors

    return Response(body, status=status.HTTP_400_BAD_REQUEST)


# ====================== CONSULTAR ======================
# GET    /api/horarios/?mes=YYYY-MM
# DELETE /api/horarios/?mes=YYYY-MM

class ScheduleMonthAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def get(self, request):
        first, last = parse_month(request.query_params.get("mes") or date.today().strftime("%Y-%m"))

        if not first:
            return bad_request("Mes inválido. Usá el formato AAAA-MM.")

        employees = (
            Employee.objects
            .select_related("group", "position")
            .exclude(fecha_baja__lt=first)
            .exclude(fecha_ingreso__gt=last)
            .order_by("apellido", "nombre")
        )

        shifts = WorkShift.objects.filter(fecha__gte=first, fecha__lte=last)

        vacations = [
            {
                "id": vacation.id,
                "employee_id": vacation.employee_id,
                "fecha_inicio": vacation.fecha_inicio,
                "fecha_fin": vacation.fecha_fin,
            }
            for vacation in approved_vacations(first, last)
        ]

        return Response({
            "mes": first.strftime("%Y-%m"),
            "employees": [employee_to_dict(employee) for employee in employees],
            "shifts": [shift_to_dict(shift) for shift in shifts],
            "vacations": vacations,
        })

    # DELETE /api/horarios/?mes=YYYY-MM  → limpia todos los horarios del mes
    def delete(self, request):
        first, last = parse_month(request.query_params.get("mes"))

        if not first:
            return bad_request("Indicá el mes a limpiar con el formato AAAA-MM.")

        deleted, _ = WorkShift.objects.filter(fecha__gte=first, fecha__lte=last).delete()

        return Response({"mes": first.strftime("%Y-%m"), "eliminados": deleted})


# ====================== ASIGNACIÓN MANUAL ======================
# PUT /api/horarios/empleado/<employee_id>/?mes=YYYY-MM
#   { "asignaciones": [ { "fecha": "2026-12-01", "hora_inicio": "08:00", "horas": 8 }, ... ] }
#
# Reemplaza los horarios del empleado en ese mes por los enviados.

class EmployeeScheduleAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def put(self, request, employee_id):
        employee = Employee.objects.filter(id=employee_id).first()

        if not employee:
            return Response({"detail": "Empleado no encontrado."}, status=status.HTTP_404_NOT_FOUND)

        if not employee.activo:
            return bad_request("Solo se pueden asignar horarios a empleados activos.")

        first, last = parse_month(request.query_params.get("mes") or request.data.get("mes"))

        if not first:
            return bad_request("Mes inválido. Usá el formato AAAA-MM.")

        rows = request.data.get("asignaciones")

        if not isinstance(rows, list):
            return bad_request("Enviá la lista de asignaciones.")

        vacation_days = vacation_days_by_employee(approved_vacations(first, last, [employee.id])).get(employee.id, set())

        errors = {}
        cleaned = []
        seen = set()

        for row in rows:
            fecha_raw = str(row.get("fecha") or "")
            key = fecha_raw or f"fila-{len(cleaned) + len(errors)}"

            try:
                fecha = date.fromisoformat(fecha_raw[:10])
            except ValueError:
                errors[key] = "Fecha inválida."
                continue

            hora_inicio = parse_time(row.get("hora_inicio"))
            horas = parse_hours(row.get("horas"))

            if not first <= fecha <= last:
                errors[key] = "La fecha no pertenece al mes seleccionado."
            elif fecha in seen:
                errors[key] = "Hay más de un horario para el mismo día."
            elif employee.fecha_ingreso and fecha < employee.fecha_ingreso:
                errors[key] = "Es anterior a la fecha de ingreso del empleado."
            elif fecha in vacation_days:
                errors[key] = "El empleado tiene vacaciones aprobadas ese día."
            elif hora_inicio is None:
                errors[key] = "Ingresá una hora de inicio válida (HH:MM)."
            elif horas is None:
                errors[key] = "La cantidad de horas debe estar entre 0,5 y 24."
            else:
                seen.add(fecha)
                cleaned.append((fecha, hora_inicio, horas))

        if errors:
            return bad_request("Revisá los horarios marcados.", errors)

        try:
            with transaction.atomic():
                WorkShift.objects.filter(employee=employee, fecha__gte=first, fecha__lte=last).delete()

                WorkShift.objects.bulk_create([
                    WorkShift(
                        employee=employee,
                        fecha=fecha,
                        hora_inicio=hora_inicio,
                        horas=horas,
                        origen=WorkShift.Origen.MANUAL,
                    )
                    for fecha, hora_inicio, horas in cleaned
                ])

        except Exception:
            return Response(
                {"detail": "No se pudieron guardar los horarios. Se conservan las asignaciones anteriores."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        shifts = WorkShift.objects.filter(employee=employee, fecha__gte=first, fecha__lte=last)

        return Response({
            "employee_id": employee.id,
            "mes": first.strftime("%Y-%m"),
            "shifts": [shift_to_dict(shift) for shift in shifts],
        })


# ====================== ASIGNACIÓN ALEATORIA ======================
# POST /api/horarios/aleatorio/
#   {
#     "mes": "2026-12",
#     "empleados": [1, 2, 3],
#     "dias_semana": [0, 1, 2, 3, 4, 5],   # 0 = lunes ... 6 = domingo
#     "dias_por_semana": 5,
#     "horas": 8,
#     "hora_inicio": "08:00",
#     "reemplazar": true
#   }
#
# Para cada empleado y cada semana del mes elige al azar `dias_por_semana`
# días entre los habilitados y les asigna el horario indicado. Así cada
# empleado trabaja la cantidad de días pedida y los francos rotan.

class RandomScheduleAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def post(self, request):
        data = request.data
        errors = {}

        first, last = parse_month(data.get("mes"))

        if not first:
            errors["mes"] = "Seleccioná un mes válido."

        try:
            weekdays = sorted({int(day) for day in data.get("dias_semana") or []})
        except (TypeError, ValueError):
            weekdays = []

        if not weekdays or any(day < 0 or day > 6 for day in weekdays):
            errors["dias_semana"] = "Seleccioná al menos un día de la semana."

        try:
            days_per_week = int(data.get("dias_por_semana"))
        except (TypeError, ValueError):
            days_per_week = 0

        if "dias_semana" not in errors and not 1 <= days_per_week <= len(weekdays):
            errors["dias_por_semana"] = f"Debe estar entre 1 y {len(weekdays)} (días habilitados)."

        hours = parse_hours(data.get("horas"))

        if hours is None:
            errors["horas"] = "La cantidad de horas debe estar entre 0,5 y 24."

        start = parse_time(data.get("hora_inicio"))

        if start is None:
            errors["hora_inicio"] = "Ingresá una hora de inicio válida (HH:MM)."

        try:
            employee_ids = [int(value) for value in data.get("empleados") or []]
        except (TypeError, ValueError):
            employee_ids = []

        employees = list(Employee.objects.filter(id__in=employee_ids, fecha_baja__isnull=True))

        if not employee_ids:
            errors["empleados"] = "Seleccioná al menos un empleado."
        elif len(employees) != len(set(employee_ids)):
            errors["empleados"] = "Hay empleados inexistentes o dados de baja en la selección."

        if errors:
            return bad_request("Revisá los parámetros marcados.", errors)

        replace = bool(data.get("reemplazar", True))
        vacation_days = vacation_days_by_employee(approved_vacations(first, last, employee_ids))

        existing = set(
            WorkShift.objects
            .filter(employee_id__in=employee_ids, fecha__gte=first, fecha__lte=last)
            .values_list("employee_id", "fecha")
        )

        weeks = self.weeks_of_month(first, last, weekdays)
        rng = random.SystemRandom()
        new_shifts = []
        skipped = 0

        for employee in employees:
            for week in weeks:
                # En semanas incompletas (inicio o fin de mes) se asignan días proporcionales.
                quota = round(days_per_week * len(week) / len(weekdays))

                candidates = [
                    day for day in week
                    if day not in vacation_days.get(employee.id, set())
                    and not (employee.fecha_ingreso and day < employee.fecha_ingreso)
                    and (replace or (employee.id, day) not in existing)
                ]

                skipped += len(week) - len(candidates)

                for day in rng.sample(candidates, min(quota, len(candidates))):
                    new_shifts.append(WorkShift(
                        employee=employee,
                        fecha=day,
                        hora_inicio=start,
                        horas=hours,
                        origen=WorkShift.Origen.ALEATORIO,
                    ))

        try:
            with transaction.atomic():
                if replace:
                    WorkShift.objects.filter(
                        employee_id__in=employee_ids, fecha__gte=first, fecha__lte=last
                    ).delete()

                WorkShift.objects.bulk_create(new_shifts)

        except Exception:
            return Response(
                {"detail": "No se pudieron generar los horarios. Se conservan las asignaciones anteriores."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        return Response({
            "mes": first.strftime("%Y-%m"),
            "created": len(new_shifts),
            "employees": len(employees),
            "skipped_days": skipped,
        }, status=status.HTTP_201_CREATED)

    @staticmethod
    def weeks_of_month(first, last, weekdays):
        """Agrupa por semana (lunes a domingo) los días habilitados del mes."""
        weeks = {}
        current = first

        while current <= last:
            if current.weekday() in weekdays:
                weeks.setdefault(current.isocalendar()[:2], []).append(current)
            current += timedelta(days=1)

        return list(weeks.values())
