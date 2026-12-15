from datetime import date
from decimal import Decimal, InvalidOperation

from django.db.models import Count, Sum
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from Users.permissions import requiere_seccion
from Employees.models import Employee, EmployeeGroup

from .models import VatBeneficiary, VatRefundDetail


def parse_period(value):
    try:
        text = str(value or "")
        if len(text) == 7:
            text += "-01"
        return date.fromisoformat(text).replace(day=1)
    except ValueError:
        return None


def parse_amount(value):
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
        return amount if amount > 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def read_employee(data, current=None):
    """CU-003: vínculo opcional con un empleado. Devuelve (empleado, error)."""
    employee_id = data.get("employee_id", current.employee_id if current else None)
    if not employee_id:
        return None, None
    employee = Employee.objects.filter(id=employee_id).first()
    return employee, (None if employee else "Empleado inválido.")


def beneficiary_to_dict(item, period=None):
    data = {
        "id": item.id, "nombre": item.nombre, "apellido": item.apellido, "delivery_method": item.delivery_method,
        "employee": ({"id": item.employee_id, "nombre": f"{item.employee.apellido}, {item.employee.nombre}"} if item.employee_id else None),
    }
    if period:
        summary = item.details.filter(period=period).aggregate(total=Sum("amount"), count=Count("id"))
        data.update({"period": period, "total": summary["total"] or Decimal("0"), "detail_count": summary["count"]})
    return data


def detail_to_dict(item):
    return {
        "id": item.id,
        "beneficiary_id": item.beneficiary_id,
        "period": item.period,
        "amount": item.amount,
        "observation": item.observation,
        "include_in_home_cash": item.include_in_home_cash,
        "cash_group": ({"id": item.cash_group_id, "nombre": item.cash_group.nombre} if item.cash_group_id else None),
    }


class VatBeneficiaryListCreateAPIView(APIView):
    permission_classes = [requiere_seccion("reintegro_iva")]

    def get(self, request):
        period = parse_period(request.query_params.get("periodo"))
        if not period:
            return Response({"detail": "Período inválido."}, status=400)
        beneficiaries = VatBeneficiary.objects.select_related("employee")
        rows = [beneficiary_to_dict(item, period) for item in beneficiaries]
        cash_total = sum((row["total"] for row in rows if row["delivery_method"] == VatBeneficiary.DeliveryMethod.CASH), Decimal("0"))
        transfer_total = sum((row["total"] for row in rows if row["delivery_method"] == VatBeneficiary.DeliveryMethod.TRANSFER), Decimal("0"))
        return Response({
            "count": len(rows),
            "period": period,
            "total": sum((row["total"] for row in rows), Decimal("0")),
            "cash_total": cash_total,
            "transfer_total": transfer_total,
            "beneficiaries_with_details": sum(1 for row in rows if row["detail_count"]),
            "beneficiaries": rows,
        })

    def post(self, request):
        nombre = str(request.data.get("nombre") or "").strip()
        apellido = str(request.data.get("apellido") or "").strip()
        delivery_method = request.data.get("delivery_method")
        errors = {}
        if not nombre:
            errors["nombre"] = "El nombre es obligatorio."
        if not apellido:
            errors["apellido"] = "El apellido es obligatorio."
        if delivery_method not in VatBeneficiary.DeliveryMethod.values:
            errors["delivery_method"] = "Seleccioná un medio de entrega válido."
        employee, employee_error = read_employee(request.data)
        if employee_error:
            errors["employee_id"] = employee_error
        if errors:
            return Response({"detail": "Revisá los datos ingresados.", "errors": errors}, status=400)
        item = VatBeneficiary.objects.create(nombre=nombre, apellido=apellido, delivery_method=delivery_method, employee=employee)
        return Response(beneficiary_to_dict(item), status=status.HTTP_201_CREATED)


class VatBeneficiaryDetailAPIView(APIView):
    permission_classes = [requiere_seccion("reintegro_iva")]

    def get_item(self, beneficiary_id):
        return VatBeneficiary.objects.filter(id=beneficiary_id).first()

    def get(self, request, beneficiary_id):
        item = self.get_item(beneficiary_id)
        return Response(beneficiary_to_dict(item)) if item else Response({"detail": "Beneficiario no encontrado."}, status=404)

    def patch(self, request, beneficiary_id):
        item = self.get_item(beneficiary_id)
        if not item:
            return Response({"detail": "Beneficiario no encontrado."}, status=404)
        nombre = str(request.data.get("nombre", item.nombre)).strip()
        apellido = str(request.data.get("apellido", item.apellido)).strip()
        delivery_method = request.data.get("delivery_method", item.delivery_method)
        if not nombre or not apellido:
            return Response({"detail": "El nombre y el apellido son obligatorios."}, status=400)
        if delivery_method not in VatBeneficiary.DeliveryMethod.values:
            return Response({"detail": "Seleccioná un medio de entrega válido."}, status=400)
        employee, employee_error = read_employee(request.data, item)
        if employee_error:
            return Response({"detail": employee_error, "errors": {"employee_id": employee_error}}, status=400)
        item.nombre = nombre
        item.apellido = apellido
        item.delivery_method = delivery_method
        item.employee = employee
        item.save(update_fields=["nombre", "apellido", "delivery_method", "employee", "updated_at"])
        return Response(beneficiary_to_dict(item))

    def delete(self, request, beneficiary_id):
        item = self.get_item(beneficiary_id)
        if not item:
            return Response({"detail": "Beneficiario no encontrado."}, status=404)
        item.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class VatRefundDetailListCreateAPIView(APIView):
    permission_classes = [requiere_seccion("reintegro_iva")]

    def get_beneficiary(self, beneficiary_id):
        return VatBeneficiary.objects.filter(id=beneficiary_id).first()

    def get(self, request, beneficiary_id):
        beneficiary = self.get_beneficiary(beneficiary_id)
        if not beneficiary:
            return Response({"detail": "Beneficiario no encontrado."}, status=404)
        period = parse_period(request.query_params.get("periodo"))
        if not period:
            return Response({"detail": "Período inválido."}, status=400)
        items = beneficiary.details.filter(period=period)
        return Response({
            "beneficiary": beneficiary_to_dict(beneficiary),
            "period": period,
            "total": items.aggregate(value=Sum("amount"))["value"] or Decimal("0"),
            "count": items.count(),
            "details": [detail_to_dict(item) for item in items],
        })

    def post(self, request, beneficiary_id):
        beneficiary = self.get_beneficiary(beneficiary_id)
        if not beneficiary:
            return Response({"detail": "Beneficiario no encontrado."}, status=404)
        period = parse_period(request.data.get("period"))
        amount = parse_amount(request.data.get("amount"))
        errors = {}
        if not period:
            errors["period"] = "Período inválido."
        if amount is None:
            errors["amount"] = "Ingresá un importe mayor a cero."
        include_in_home_cash = bool(request.data.get("include_in_home_cash", False))
        cash_group_id = request.data.get("cash_group_id")
        cash_group = EmployeeGroup.objects.filter(id=cash_group_id).first() if cash_group_id else None
        if cash_group_id and not cash_group:
            errors["cash_group_id"] = "Grupo inválido."
        if errors:
            return Response({"detail": "Revisá los datos ingresados.", "errors": errors}, status=400)
        item = VatRefundDetail.objects.create(
            beneficiary=beneficiary,
            period=period,
            amount=amount,
            observation=str(request.data.get("observation") or "").strip(),
            include_in_home_cash=include_in_home_cash,
            cash_group=cash_group,
        )
        return Response(detail_to_dict(item), status=status.HTTP_201_CREATED)


class VatRefundDetailAPIView(APIView):
    permission_classes = [requiere_seccion("reintegro_iva")]

    def get_item(self, beneficiary_id, detail_id):
        return VatRefundDetail.objects.filter(id=detail_id, beneficiary_id=beneficiary_id).first()

    def patch(self, request, beneficiary_id, detail_id):
        item = self.get_item(beneficiary_id, detail_id)
        if not item:
            return Response({"detail": "Detalle no encontrado."}, status=404)
        period = parse_period(request.data.get("period", item.period))
        amount = parse_amount(request.data.get("amount", item.amount))
        if not period or amount is None:
            return Response({"detail": "Revisá el período y el importe."}, status=400)
        item.period = period
        item.amount = amount
        item.observation = str(request.data.get("observation", item.observation) or "").strip()
        include_in_home_cash = request.data.get("include_in_home_cash", item.include_in_home_cash)
        if isinstance(include_in_home_cash, str): include_in_home_cash = include_in_home_cash.lower() in ("true", "1", "yes")
        cash_group_id = request.data.get("cash_group_id", item.cash_group_id)
        cash_group = EmployeeGroup.objects.filter(id=cash_group_id).first() if cash_group_id else None
        if cash_group_id and not cash_group:
            return Response({"detail": "Grupo inválido."}, status=400)
        item.include_in_home_cash = bool(include_in_home_cash)
        item.cash_group = cash_group
        item.save(update_fields=["period", "amount", "observation", "include_in_home_cash", "cash_group", "updated_at"])
        return Response(detail_to_dict(item))

    def delete(self, request, beneficiary_id, detail_id):
        item = self.get_item(beneficiary_id, detail_id)
        if not item:
            return Response({"detail": "Detalle no encontrado."}, status=404)
        item.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
