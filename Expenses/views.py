from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db.models import Sum
from django.http import FileResponse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from Users.permissions import requiere_seccion
from Employees.models import Employee, EmployeeGroup
from Loans.models import Loan, LoanInstallment
from Salaries.models import Salary
from VatRefunds.models import VatBeneficiary, VatRefundDetail
from .models import Expense, ExpenseAttachment, HomeCashSetting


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


def attachment_to_dict(item):
    return {"id": item.id, "name": item.original_name, "content_type": item.content_type, "size": item.size, "created_at": item.created_at, "download_url": f"/api/gastos/{item.expense_id}/comprobantes/{item.id}/descargar/"}


def expense_to_dict(item, include_attachments=False):
    data = {"id": item.id, "period": item.period, "category": item.category, "description": item.description, "amount": item.amount, "observation": item.observation, "copied_from_id": item.copied_from_id, "payment_method": item.payment_method, "is_paid": item.is_paid, "paid_at": item.paid_at, "include_in_home_cash": item.include_in_home_cash, "cash_group": ({"id": item.cash_group_id, "nombre": item.cash_group.nombre} if item.cash_group_id else None), "employee": ({"id": item.employee_id, "nombre": f"{item.employee.apellido}, {item.employee.nombre}"} if item.employee_id else None), "attachment_count": item.attachments.count()}
    if include_attachments:
        data["attachments"] = [attachment_to_dict(attachment) for attachment in item.attachments.all()]
    return data


def add_months(value, months):
    index = value.month - 1 + months
    year = value.year + index // 12
    month = index % 12 + 1
    return date(year, month, min(value.day, monthrange(year, month)[1]))


def validate_payload(data, current=None):
    period = parse_period(data.get("period", current.period if current else None))
    category = data.get("category", current.category if current else None)
    description = str(data.get("description", current.description if current else "") or "").strip()
    amount = parse_amount(data.get("amount", current.amount if current else None))
    observation = str(data.get("observation", current.observation if current else "") or "").strip()
    payment_method = data.get("payment_method", current.payment_method if current else Expense.PaymentMethod.TRANSFER)
    is_paid = data.get("is_paid", current.is_paid if current else False)
    if isinstance(is_paid, str):
        is_paid = is_paid.lower() in ("true", "1", "yes")
    paid_at_raw = data.get("paid_at", current.paid_at if current else None)
    include_in_home_cash = data.get("include_in_home_cash", current.include_in_home_cash if current else False)
    if isinstance(include_in_home_cash, str): include_in_home_cash = include_in_home_cash.lower() in ("true", "1", "yes")
    cash_group_id = data.get("cash_group_id", current.cash_group_id if current else None)
    cash_group = EmployeeGroup.objects.filter(id=cash_group_id).first() if cash_group_id else None
    # CU-003: vínculo opcional con un empleado, para filtrar el dashboard histórico.
    employee_id = data.get("employee_id", current.employee_id if current else None)
    employee = Employee.objects.filter(id=employee_id).first() if employee_id else None
    paid_at = None
    if paid_at_raw:
        try:
            paid_at = date.fromisoformat(str(paid_at_raw))
        except ValueError:
            pass
    errors = {}
    if not period: errors["period"] = "Período inválido."
    if category not in Expense.Category.values: errors["category"] = "Categoría inválida."
    if not description: errors["description"] = "La descripción es obligatoria."
    if amount is None: errors["amount"] = "Ingresá un importe mayor a cero."
    if payment_method not in Expense.PaymentMethod.values: errors["payment_method"] = "Tipo de pago inválido."
    if is_paid and not paid_at: errors["paid_at"] = "Indicá cuándo se realizó el pago."
    if paid_at_raw and not paid_at: errors["paid_at"] = "Fecha de pago inválida."
    if cash_group_id and not cash_group: errors["cash_group_id"] = "Grupo inválido."
    if employee_id and not employee: errors["employee_id"] = "Empleado inválido."
    if not is_paid: paid_at = None
    return {"period": period, "category": category, "description": description, "amount": amount, "observation": observation, "payment_method": payment_method, "is_paid": bool(is_paid), "paid_at": paid_at, "include_in_home_cash": bool(include_in_home_cash), "cash_group": cash_group, "employee": employee}, errors


class ExpenseListCreateAPIView(APIView):
    permission_classes = [requiere_seccion("gastos")]

    def get(self, request):
        period = parse_period(request.query_params.get("periodo"))
        if not period:
            return Response({"detail": "Período inválido."}, status=400)
        items = Expense.objects.filter(period=period).select_related("employee", "cash_group")
        totals = {category: items.filter(category=category).aggregate(value=Sum("amount"))["value"] or Decimal("0") for category in Expense.Category.values}
        payment_totals = {method: items.filter(payment_method=method).aggregate(value=Sum("amount"))["value"] or Decimal("0") for method in Expense.PaymentMethod.values}
        return Response({"period": period, "count": items.count(), "total": sum(totals.values(), Decimal("0")), "totals": totals, "payment_totals": payment_totals, "expenses": [expense_to_dict(item) for item in items]})

    def post(self, request):
        cleaned, errors = validate_payload(request.data)
        if errors: return Response({"detail": "Revisá los datos ingresados.", "errors": errors}, status=400)
        item = Expense.objects.create(**cleaned)
        return Response(expense_to_dict(item), status=status.HTTP_201_CREATED)


class ExpenseDetailAPIView(APIView):
    permission_classes = [requiere_seccion("gastos")]

    def get_item(self, expense_id):
        return Expense.objects.filter(id=expense_id).first()

    def get(self, request, expense_id):
        item = self.get_item(expense_id)
        if not item: return Response({"detail": "Gasto no encontrado."}, status=404)
        return Response(expense_to_dict(item, include_attachments=True))

    def patch(self, request, expense_id):
        item = self.get_item(expense_id)
        if not item: return Response({"detail": "Gasto no encontrado."}, status=404)
        cleaned, errors = validate_payload(request.data, item)
        if errors: return Response({"detail": "Revisá los datos ingresados.", "errors": errors}, status=400)
        for field, value in cleaned.items(): setattr(item, field, value)
        item.save()
        return Response(expense_to_dict(item))

    def delete(self, request, expense_id):
        item = self.get_item(expense_id)
        if not item: return Response({"detail": "Gasto no encontrado."}, status=404)
        item.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ExpenseCopyPreviousAPIView(APIView):
    permission_classes = [requiere_seccion("gastos")]

    def get(self, request):
        target_period = parse_period(request.query_params.get("periodo"))
        if not target_period:
            return Response({"detail": "Período inválido."}, status=400)
        previous_period = add_months(target_period, -1)
        items = Expense.objects.filter(period=previous_period)
        return Response({"period": previous_period, "expenses": [expense_to_dict(item) for item in items]})

    def post(self, request):
        target_period = parse_period(request.data.get("period"))
        raw_ids = request.data.get("expense_ids")
        if not target_period or not isinstance(raw_ids, list):
            return Response({"detail": "Revisá el período y la selección."}, status=400)
        previous_period = add_months(target_period, -1)
        selected = list(Expense.objects.filter(id__in=raw_ids, period=previous_period))
        already_copied = set(Expense.objects.filter(period=target_period, copied_from_id__in=[item.id for item in selected]).values_list("copied_from_id", flat=True))
        copies = [Expense(period=target_period, category=item.category, description=item.description, amount=None, observation=item.observation, payment_method=item.payment_method, employee_id=item.employee_id, copied_from=item) for item in selected if item.id not in already_copied]
        Expense.objects.bulk_create(copies)
        return Response({"created": len(copies), "skipped": len(selected) - len(copies)}, status=status.HTTP_201_CREATED)


class ExpenseAttachmentListCreateAPIView(APIView):
    permission_classes = [requiere_seccion("gastos")]

    def post(self, request, expense_id):
        expense = Expense.objects.filter(id=expense_id).first()
        if not expense: return Response({"detail": "Gasto no encontrado."}, status=404)
        uploaded = request.FILES.get("file")
        if not uploaded: return Response({"detail": "Seleccioná un archivo."}, status=400)
        if uploaded.size > 10 * 1024 * 1024: return Response({"detail": "El archivo no puede superar los 10 MB."}, status=400)
        allowed = {"application/pdf", "image/jpeg", "image/png", "image/webp"}
        if uploaded.content_type not in allowed: return Response({"detail": "Solo se permiten PDF o imágenes JPG, PNG y WEBP."}, status=400)
        attachment = ExpenseAttachment.objects.create(expense=expense, file=uploaded, original_name=uploaded.name[:255], content_type=uploaded.content_type or "", size=uploaded.size)
        return Response(attachment_to_dict(attachment), status=status.HTTP_201_CREATED)


class ExpenseAttachmentDetailAPIView(APIView):
    permission_classes = [requiere_seccion("gastos")]

    def get_item(self, expense_id, attachment_id):
        return ExpenseAttachment.objects.filter(id=attachment_id, expense_id=expense_id).first()

    def get(self, request, expense_id, attachment_id):
        item = self.get_item(expense_id, attachment_id)
        if not item: return Response({"detail": "Comprobante no encontrado."}, status=404)
        return FileResponse(item.file.open("rb"), as_attachment=True, filename=item.original_name, content_type=item.content_type or "application/octet-stream")

    def delete(self, request, expense_id, attachment_id):
        item = self.get_item(expense_id, attachment_id)
        if not item: return Response({"detail": "Comprobante no encontrado."}, status=404)
        stored_file = item.file
        item.delete()
        stored_file.delete(save=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


class HomeCashDashboardAPIView(APIView):
    permission_classes = [requiere_seccion("inicio")]

    def get(self, request):
        period = parse_period(request.query_params.get("periodo"))
        if not period: return Response({"detail": "Período inválido."}, status=400)
        salaries = Salary.objects.filter(periodo=period, anulado=False).select_related("employee__group")
        expenses = Expense.objects.filter(period=period, payment_method=Expense.PaymentMethod.CASH, include_in_home_cash=True).select_related("cash_group")
        vat_details = VatRefundDetail.objects.filter(period=period, beneficiary__delivery_method=VatBeneficiary.DeliveryMethod.CASH, include_in_home_cash=True).select_related("cash_group")
        setting, _ = HomeCashSetting.objects.get_or_create(period=period)
        salary_total = sum((item.ajuste_efectivo for item in salaries), Decimal("0"))
        expense_total = expenses.aggregate(value=Sum("amount"))["value"] or Decimal("0")
        vat_total = vat_details.aggregate(value=Sum("amount"))["value"] or Decimal("0")
        all_expenses = Expense.objects.filter(period=period)
        all_vat_details = VatRefundDetail.objects.filter(period=period)
        active_loans = Loan.objects.filter(status=Loan.Status.ACTIVE)
        salary_grand_total = sum((item.sueldo_total for item in salaries), Decimal("0"))
        salary_transfer_total = sum((item.transferencia_real for item in salaries), Decimal("0"))
        loan_outstanding = sum((item.balance for item in active_loans), Decimal("0"))
        loan_collected = LoanInstallment.objects.filter(payment_date__year=period.year, payment_date__month=period.month).aggregate(value=Sum("paid_amount"))["value"] or Decimal("0")
        unpaid_expenses = all_expenses.filter(is_paid=False)
        group_values = {}

        def add(group, source, amount):
            key = group.id if group else None
            row = group_values.setdefault(key, {"group_id": key, "group_name": group.nombre if group else "Sin grupo", "salaries": Decimal("0"), "vat": Decimal("0"), "expenses": Decimal("0"), "starlink": Decimal("0"), "total": Decimal("0")})
            row[source] += amount
            row["total"] += amount

        for item in salaries: add(item.employee.group, "salaries", item.ajuste_efectivo)
        for item in expenses: add(item.cash_group, "expenses", item.amount or Decimal("0"))
        for item in vat_details: add(item.cash_group, "vat", item.amount)
        if setting.starlink_amount: add(setting.starlink_group, "starlink", setting.starlink_amount)
        groups = sorted(group_values.values(), key=lambda row: (row["group_id"] is None, row["group_name"].lower()))
        return Response({"period": period, "salary_cash": salary_total, "vat_cash": vat_total, "expense_cash": expense_total, "starlink": setting.starlink_amount, "starlink_group_id": setting.starlink_group_id, "total_cash": salary_total + vat_total + expense_total + setting.starlink_amount, "groups": groups, "overview": {"active_employees": Employee.objects.filter(fecha_baja__isnull=True).count(), "liquidated_salaries": salaries.count(), "salary_total": salary_grand_total, "salary_transfer": salary_transfer_total, "expenses_total": all_expenses.aggregate(value=Sum("amount"))["value"] or Decimal("0"), "unpaid_expenses": unpaid_expenses.count(), "unpaid_expenses_total": unpaid_expenses.aggregate(value=Sum("amount"))["value"] or Decimal("0"), "vat_total": all_vat_details.aggregate(value=Sum("amount"))["value"] or Decimal("0"), "active_loans": active_loans.count(), "loan_outstanding": loan_outstanding, "loan_collected": loan_collected}})

    def patch(self, request):
        period = parse_period(request.data.get("period"))
        amount_raw = request.data.get("starlink_amount", 0)
        try:
            amount = Decimal(str(amount_raw)).quantize(Decimal("0.01"))
            if amount < 0: raise InvalidOperation
        except (InvalidOperation, TypeError, ValueError):
            return Response({"detail": "Ingresá un importe de Starlink válido."}, status=400)
        group_id = request.data.get("starlink_group_id")
        group = EmployeeGroup.objects.filter(id=group_id).first() if group_id else None
        if group_id and not group: return Response({"detail": "Grupo inválido."}, status=400)
        if not period: return Response({"detail": "Período inválido."}, status=400)
        setting, _ = HomeCashSetting.objects.update_or_create(period=period, defaults={"starlink_amount": amount, "starlink_group": group})
        return Response({"period": setting.period, "starlink_amount": setting.starlink_amount, "starlink_group_id": setting.starlink_group_id})
