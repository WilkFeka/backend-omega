from django.db import IntegrityError, transaction
from django.db.models import Q

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Employee, EmployeeGroup, EmployeePosition
from .operations import (
    DarDeBajaEmpleado,
    DatosInvalidos,
    ModificarEmpleado,
    OperacionNoCompletada,
    ReincorporarEmpleado,
    RegistrarEmpleado,
)
from Users.permissions import requiere_seccion


def employee_to_dict(employee):
    return {
        "id": employee.id,
        "nombre": employee.nombre,
        "apellido": employee.apellido,
        "direccion": employee.direccion,
        "matricula": employee.matricula,
        "gremio": employee.gremio,
        "telefono": employee.telefono,
        "fecha_nacimiento": employee.fecha_nacimiento,
        "fecha_ingreso": employee.fecha_ingreso,
        "fecha_baja": employee.fecha_baja,
        "estado": employee.estado,
        "group": (
            {"id": employee.group_id, "nombre": employee.group.nombre}
            if employee.group_id else None
        ),
        "position": (
            {"id": employee.position_id, "nombre": employee.position.nombre}
            if employee.position_id else None
        )
    }


def filter_employees(queryset, params):
    """
    CU-001-004-001 Buscar empleado: aplica en conjunto la búsqueda por nombre
    y los filtros por grupo, cargo, gremio y estado.
    """
    search = (params.get("search") or "").strip()

    if search:
        for term in search.split():
            queryset = queryset.filter(Q(nombre__icontains=term) | Q(apellido__icontains=term))

    if params.get("group"):
        queryset = queryset.filter(group_id=params["group"])

    if params.get("position"):
        queryset = queryset.filter(position_id=params["position"])

    if params.get("gremio"):
        queryset = queryset.filter(gremio__iexact=params["gremio"])

    estado = (params.get("estado") or "").upper()

    if estado == Employee.Estado.ACTIVO:
        queryset = queryset.filter(fecha_baja__isnull=True)
    elif estado == Employee.Estado.INACTIVO:
        queryset = queryset.filter(fecha_baja__isnull=False)

    return queryset


def run_operation(operation, request, data, success_status=status.HTTP_200_OK):
    """Ejecuta una operación de empleado y traduce sus resultados a HTTP."""
    try:
        employee = operation.ejecutar(request.user, data)

    except DatosInvalidos as error:
        return Response(
            {"detail": error.mensaje, "errors": error.errores},
            status=status.HTTP_400_BAD_REQUEST
        )

    except OperacionNoCompletada as error:
        return Response(
            {"detail": str(error)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )

    employee = Employee.objects.select_related("group", "position").get(id=employee.id)

    return Response(employee_to_dict(employee), status=success_status)


def employee_not_found():
    return Response(
        {"detail": "Empleado no encontrado."},
        status=status.HTTP_404_NOT_FOUND
    )


# ====================== EMPLOYEES ======================
# GET  /api/empleados/?search=&group=&position=&gremio=&estado=
# POST /api/empleados/

class EmployeeListCreateAPIView(APIView):

    permission_classes = [requiere_seccion("empleados", lectura=("prestamos", "sueldos", "usuarios"))]

    # CU-001-004 Ver lista empleados
    def get(self, request):
        all_employees = Employee.objects.all()

        employees = filter_employees(
            all_employees.select_related("group", "position"),
            request.query_params
        ).order_by("apellido", "nombre")

        data = [employee_to_dict(employee) for employee in employees]

        gremios = sorted(
            {gremio for gremio in all_employees.values_list("gremio", flat=True) if gremio},
            key=str.lower
        )

        return Response({
            "count": len(data),
            "total": all_employees.count(),
            "gremios": gremios,
            "employees": data
        })

    # CU-001-001 Registrar empleado
    def post(self, request):
        return run_operation(
            RegistrarEmpleado(),
            request,
            request.data,
            success_status=status.HTTP_201_CREATED
        )


# ====================== EMPLOYEE DETAIL ======================
# GET   /api/empleados/<id>/
# PATCH /api/empleados/<id>/
#
# No hay DELETE: la baja es lógica (CU-001-003) y conserva los antecedentes.

class EmployeeDetailAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def get(self, request, employee_id):
        employee = Employee.objects.select_related("group", "position").filter(id=employee_id).first()

        if not employee:
            return employee_not_found()

        return Response(employee_to_dict(employee))

    # CU-001-002 Modificar empleado
    def patch(self, request, employee_id):
        employee = Employee.objects.filter(id=employee_id).first()

        if not employee:
            return employee_not_found()

        return run_operation(ModificarEmpleado(employee), request, request.data)


# ====================== BAJA / REINCORPORACIÓN ======================
# POST /api/empleados/<id>/baja/
# POST /api/empleados/<id>/reincorporar/

class EmployeeDeactivateAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    # CU-001-003 Baja empleado
    def post(self, request, employee_id):
        employee = Employee.objects.filter(id=employee_id).first()

        if not employee:
            return employee_not_found()

        return run_operation(DarDeBajaEmpleado(employee), request, request.data)


class EmployeeReactivateAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def post(self, request, employee_id):
        employee = Employee.objects.filter(id=employee_id).first()

        if not employee:
            return employee_not_found()

        return run_operation(ReincorporarEmpleado(employee), request, request.data)


# ====================== EMPLOYEE GROUPS ======================

def group_to_dict(group):
    return {
        "id": group.id,
        "nombre": group.nombre,
        "employee_count": group.employees.count()
    }


class EmployeeGroupListCreateAPIView(APIView):

    permission_classes = [requiere_seccion("empleados", lectura=("gastos", "inicio", "reintegro_iva", "sueldos", "prestamos"))]

    def get(self, request):
        groups = EmployeeGroup.objects.all().order_by("nombre")
        data = [group_to_dict(group) for group in groups]
        return Response({"count": len(data), "groups": data})

    def post(self, request):
        nombre = str(request.data.get("nombre", "")).strip()

        if not nombre:
            return Response(
                {"detail": "El nombre del grupo es obligatorio."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if EmployeeGroup.objects.filter(nombre__iexact=nombre).exists():
            return Response(
                {"detail": "Ya existe un grupo con ese nombre."},
                status=status.HTTP_409_CONFLICT
            )

        group = EmployeeGroup.objects.create(nombre=nombre)
        return Response(group_to_dict(group), status=status.HTTP_201_CREATED)


class EmployeeGroupDetailAPIView(APIView):

    permission_classes = [requiere_seccion("empleados")]

    def get_group(self, group_id):
        return EmployeeGroup.objects.filter(id=group_id).first()

    def patch(self, request, group_id):
        group = self.get_group(group_id)

        if not group:
            return Response(
                {"detail": "Grupo no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        nombre = str(request.data.get("nombre", "")).strip()

        if not nombre:
            return Response(
                {"detail": "El nombre del grupo es obligatorio."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if EmployeeGroup.objects.filter(nombre__iexact=nombre).exclude(
            id=group.id
        ).exists():
            return Response(
                {"detail": "Ya existe un grupo con ese nombre."},
                status=status.HTTP_409_CONFLICT
            )

        group.nombre = nombre
        group.save(update_fields=["nombre"])
        return Response(group_to_dict(group))

    def delete(self, request, group_id):
        group = self.get_group(group_id)

        if not group:
            return Response(
                {"detail": "Grupo no encontrado."},
                status=status.HTTP_404_NOT_FOUND
            )

        group.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ====================== EMPLOYEE POSITIONS ======================

def position_to_dict(position):
    return {
        "id": position.id,
        "nombre": position.nombre,
        "employee_count": position.employees.count()
    }


class EmployeePositionListCreateAPIView(APIView):
    permission_classes = [requiere_seccion("empleados")]

    def get(self, request):
        positions = EmployeePosition.objects.all().order_by("nombre")
        data = [position_to_dict(position) for position in positions]
        return Response({"count": len(data), "positions": data})

    def post(self, request):
        nombre = str(request.data.get("nombre", "")).strip()
        if not nombre:
            return Response({"detail": "El nombre del cargo es obligatorio."}, status=status.HTTP_400_BAD_REQUEST)
        if EmployeePosition.objects.filter(nombre__iexact=nombre).exists():
            return Response({"detail": "Ya existe un cargo con ese nombre."}, status=status.HTTP_409_CONFLICT)
        position = EmployeePosition.objects.create(nombre=nombre)
        return Response(position_to_dict(position), status=status.HTTP_201_CREATED)


class EmployeePositionDetailAPIView(APIView):
    permission_classes = [requiere_seccion("empleados")]

    def get_position(self, position_id):
        return EmployeePosition.objects.filter(id=position_id).first()

    def patch(self, request, position_id):
        position = self.get_position(position_id)
        if not position:
            return Response({"detail": "Cargo no encontrado."}, status=status.HTTP_404_NOT_FOUND)
        nombre = str(request.data.get("nombre", "")).strip()
        if not nombre:
            return Response({"detail": "El nombre del cargo es obligatorio."}, status=status.HTTP_400_BAD_REQUEST)
        if EmployeePosition.objects.filter(nombre__iexact=nombre).exclude(id=position.id).exists():
            return Response({"detail": "Ya existe un cargo con ese nombre."}, status=status.HTTP_409_CONFLICT)
        position.nombre = nombre
        position.save(update_fields=["nombre"])
        return Response(position_to_dict(position))

    def delete(self, request, position_id):
        position = self.get_position(position_id)
        if not position:
            return Response({"detail": "Cargo no encontrado."}, status=status.HTTP_404_NOT_FOUND)
        position.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# =========================================================
# GET /api/empleados/opciones/
# Lista liviana (id y nombre) para vincular gastos o beneficiarios
# de IVA a un empleado sin requerir la sección Empleados.
# =========================================================

class EmployeeOptionsAPIView(APIView):
    permission_classes = [requiere_seccion("empleados", "gastos", "reintegro_iva", "dashboard")]

    def get(self, request):
        return Response({
            "employees": [
                {"id": item.id, "nombre": f"{item.apellido}, {item.nombre}", "activo": item.fecha_baja is None}
                for item in Employee.objects.order_by("apellido", "nombre")
            ]
        })
