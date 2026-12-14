from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from Tenancy.context import tenant_context
from Tenancy.models import Tenant, TenantMembership

from .models import Employee, EmployeeGroup, VacationBalance, VacationRequest, WorkShift
from .operations import (
    DarDeBajaEmpleado,
    DatosInvalidos,
    ModificarEmpleado,
    OperacionNoCompletada,
    RegistrarEmpleado,
)


VALID_EMPLOYEE = {
    "nombre": "Ana",
    "apellido": "Pérez",
    "fecha_nacimiento": "1990-05-10",
    "fecha_ingreso": "2015-03-01",
    "telefono": "+54 341 555-1234",
    "matricula": "M-100",
}


@override_settings(ALLOWED_HOSTS=["*"])
class TenantApiTestCase(TestCase):
    """Dos empresas en la misma base, con un administrador cada una."""

    @classmethod
    def setUpTestData(cls):
        cls.tenant_a = Tenant.objects.create(name="A", slug="a", domain="a.localhost", database_alias="default")
        cls.tenant_b = Tenant.objects.create(name="B", slug="b", domain="b.localhost", database_alias="default")
        cls.admin_a = User.objects.create_user("admin_a", password="x", is_staff=True)
        cls.admin_b = User.objects.create_user("admin_b", password="x", is_staff=True)
        TenantMembership.objects.create(user=cls.admin_a, tenant=cls.tenant_a)
        TenantMembership.objects.create(user=cls.admin_b, tenant=cls.tenant_b)

    def client_for(self, user, tenant):
        client = APIClient(SERVER_NAME=tenant.domain)
        client.force_login(user)
        session = client.session
        session["tenant_id"] = tenant.id
        session.save()
        return client

    def setUp(self):
        self.api = self.client_for(self.admin_a, self.tenant_a)

    def create_employee(self, tenant=None, **extra):
        with tenant_context((tenant or self.tenant_a).id):
            data = {"nombre": "Juan", "apellido": "Gómez", "fecha_nacimiento": date(1985, 1, 1),
                    "fecha_ingreso": date(2010, 1, 1)}
            data.update(extra)
            return Employee.objects.create(**data)


class TenantIsolationTests(TenantApiTestCase):

    def test_registros_guardan_la_empresa_y_no_se_ven_desde_otra(self):
        response = self.api.post("/api/empleados/", VALID_EMPLOYEE, format="json")
        self.assertEqual(response.status_code, 201, response.data)

        employee = Employee.all_tenants.get(id=response.data["id"])
        self.assertEqual(employee.tenant_id, self.tenant_a.id)

        other = self.client_for(self.admin_b, self.tenant_b)
        self.assertEqual(other.get("/api/empleados/").data["count"], 0)
        self.assertEqual(other.get(f"/api/empleados/{employee.id}/").status_code, 404)

    def test_mismo_nombre_de_grupo_en_distintas_empresas(self):
        self.assertEqual(self.api.post("/api/empleados/grupos/", {"nombre": "Puerto"}, format="json").status_code, 201)
        other = self.client_for(self.admin_b, self.tenant_b)
        self.assertEqual(other.post("/api/empleados/grupos/", {"nombre": "Puerto"}, format="json").status_code, 201)
        self.assertEqual(EmployeeGroup.all_tenants.filter(nombre="Puerto").count(), 2)

    def test_no_se_puede_asignar_un_grupo_de_otra_empresa(self):
        with tenant_context(self.tenant_b.id):
            group_b = EmployeeGroup.objects.create(nombre="Ajeno")

        response = self.api.post("/api/empleados/", {**VALID_EMPLOYEE, "group_id": group_b.id}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("group_id", response.data["errors"])


class OperacionEmpleadoTests(TenantApiTestCase):

    def test_validar_datos_indica_los_campos_a_corregir(self):
        response = self.api.post("/api/empleados/", {
            "nombre": "",
            "apellido": "P3rez",
            "fecha_nacimiento": "2020-01-01",
            "telefono": "abc",
        }, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            set(response.data["errors"]),
            {"nombre", "apellido", "fecha_nacimiento", "telefono"},
        )

    def test_matricula_repetida(self):
        self.create_employee(matricula="M-100")
        response = self.api.post("/api/empleados/", VALID_EMPLOYEE, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("matricula", response.data["errors"])

    def test_modificar_parcial_conserva_los_demas_datos(self):
        employee = self.create_employee(telefono="341 1234567")
        response = self.api.patch(f"/api/empleados/{employee.id}/", {"gremio": "SUPA"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        employee.refresh_from_db()
        self.assertEqual(employee.gremio, "SUPA")
        self.assertEqual(employee.telefono, "341 1234567")

    def test_datos_invalidos_no_abren_transaccion(self):
        operation = RegistrarEmpleado()

        with tenant_context(self.tenant_a.id), mock.patch.object(operation, "_iniciar_transaccion") as begin:
            with self.assertRaises(DatosInvalidos):
                operation.ejecutar(self.admin_a, {"nombre": ""})

        begin.assert_not_called()

    def test_falla_al_aplicar_revierte_la_transaccion(self):
        employee = self.create_employee()

        with tenant_context(self.tenant_a.id):
            WorkShift.objects.create(employee=employee, fecha=date.today() + timedelta(days=5),
                                     hora_inicio="08:00", horas=8)

            # La baja guarda la fecha y luego falla: nada debe quedar aplicado.
            with mock.patch.object(WorkShift.objects, "filter", side_effect=RuntimeError("db caída")):
                with self.assertRaises(OperacionNoCompletada):
                    DarDeBajaEmpleado(employee).ejecutar(self.admin_a, {})

            employee.refresh_from_db()
            self.assertIsNone(employee.fecha_baja)
            self.assertEqual(WorkShift.objects.filter(employee=employee).count(), 1)

    def test_modificar_usa_el_mismo_esqueleto(self):
        employee = self.create_employee()

        with tenant_context(self.tenant_a.id):
            result = ModificarEmpleado(employee).ejecutar(self.admin_a, {"nombre": "Juana"})

        self.assertEqual(result.nombre, "Juana")


class BajaEmpleadoTests(TenantApiTestCase):

    def test_baja_logica_conserva_el_registro(self):
        employee = self.create_employee()

        response = self.api.post(f"/api/empleados/{employee.id}/baja/", {}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["estado"], "INACTIVO")
        self.assertTrue(Employee.all_tenants.filter(id=employee.id).exists())

        self.assertEqual(self.api.delete(f"/api/empleados/{employee.id}/").status_code, 405)

    def test_no_se_puede_dar_de_baja_dos_veces(self):
        employee = self.create_employee(fecha_baja=date(2024, 1, 1))
        response = self.api.post(f"/api/empleados/{employee.id}/baja/", {}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_baja_cancela_vacaciones_futuras_y_devuelve_el_saldo(self):
        employee = self.create_employee()
        start = date.today() + timedelta(days=10)

        created = self.api.post("/api/vacaciones/", {
            "employee_id": employee.id,
            "fecha_inicio": start.isoformat(),
            "fecha_fin": (start + timedelta(days=4)).isoformat(),
        }, format="json")
        self.api.post(f"/api/vacaciones/{created.data['id']}/aprobar/")

        self.api.post(f"/api/empleados/{employee.id}/baja/", {}, format="json")

        with tenant_context(self.tenant_a.id):
            request = VacationRequest.objects.get(id=created.data["id"])
            self.assertEqual(request.estado, VacationRequest.Estado.CANCELADA)
            self.assertEqual(VacationBalance.objects.get(employee=employee, anio=start.year).dias_tomados, 0)

    def test_reincorporar(self):
        employee = self.create_employee(fecha_baja=date(2024, 1, 1))
        response = self.api.post(f"/api/empleados/{employee.id}/reincorporar/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["estado"], "ACTIVO")


class VacacionesTests(TenantApiTestCase):

    def request_vacation(self, employee, start, days):
        return self.api.post("/api/vacaciones/", {
            "employee_id": employee.id,
            "fecha_inicio": start.isoformat(),
            "fecha_fin": (start + timedelta(days=days - 1)).isoformat(),
        }, format="json")

    def test_aprobar_actualiza_el_saldo(self):
        employee = self.create_employee(fecha_ingreso=date(2010, 1, 1))  # 21+ días por antigüedad
        response = self.request_vacation(employee, date(2026, 1, 5), 7)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["dias"], 7)

        approved = self.api.post(f"/api/vacaciones/{response.data['id']}/aprobar/")
        self.assertEqual(approved.status_code, 200, approved.data)
        self.assertEqual(approved.data["estado"], "APROBADA")
        self.assertEqual(approved.data["saldo"]["dias_tomados"], 7)

    def test_rechazar_requiere_motivo_y_no_toca_el_saldo(self):
        employee = self.create_employee()
        response = self.request_vacation(employee, date(2026, 2, 2), 3)

        self.assertEqual(self.api.post(f"/api/vacaciones/{response.data['id']}/rechazar/", {}).status_code, 400)

        rejected = self.api.post(f"/api/vacaciones/{response.data['id']}/rechazar/", {"motivo": "Temporada alta"})
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.data["motivo_rechazo"], "Temporada alta")
        self.assertEqual(rejected.data["saldo"]["dias_tomados"], 0)

    def test_saldo_insuficiente(self):
        employee = self.create_employee(fecha_ingreso=date(2025, 1, 1))  # 14 días
        response = self.request_vacation(employee, date(2026, 3, 1), 20)
        result = self.api.post(f"/api/vacaciones/{response.data['id']}/aprobar/")
        self.assertEqual(result.status_code, 400)

        with tenant_context(self.tenant_a.id):
            self.assertEqual(VacationRequest.objects.get(id=response.data["id"]).estado, "PENDIENTE")

    def test_superposicion(self):
        employee = self.create_employee()
        self.request_vacation(employee, date(2026, 4, 1), 5)
        self.assertEqual(self.request_vacation(employee, date(2026, 4, 3), 5).status_code, 400)

    def test_cancelar_aprobada_devuelve_los_dias(self):
        employee = self.create_employee()
        response = self.request_vacation(employee, date(2026, 5, 4), 5)
        self.api.post(f"/api/vacaciones/{response.data['id']}/aprobar/")
        cancelled = self.api.post(f"/api/vacaciones/{response.data['id']}/cancelar/")
        self.assertEqual(cancelled.data["estado"], "CANCELADA")
        self.assertEqual(cancelled.data["saldo"]["dias_tomados"], 0)


class HorariosTests(TenantApiTestCase):

    def test_asignacion_manual_reemplaza_el_mes(self):
        employee = self.create_employee()
        url = f"/api/horarios/empleado/{employee.id}/?mes=2026-12"

        response = self.api.put(url, {"asignaciones": [
            {"fecha": "2026-12-01", "hora_inicio": "22:00", "horas": 8},
            {"fecha": "2026-12-02", "hora_inicio": "08:00", "horas": 8},
        ]}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["shifts"][0]["termina_al_dia_siguiente"])

        self.api.put(url, {"asignaciones": [{"fecha": "2026-12-03", "hora_inicio": "08:00", "horas": 6}]}, format="json")
        month = self.api.get("/api/horarios/?mes=2026-12")
        self.assertEqual([shift["fecha"] for shift in month.data["shifts"]], [date(2026, 12, 3)])

    def test_no_asigna_en_vacaciones_aprobadas(self):
        employee = self.create_employee()
        created = self.api.post("/api/vacaciones/", {
            "employee_id": employee.id, "fecha_inicio": "2026-12-14", "fecha_fin": "2026-12-18",
        }, format="json")
        self.api.post(f"/api/vacaciones/{created.data['id']}/aprobar/")

        response = self.api.put(f"/api/horarios/empleado/{employee.id}/?mes=2026-12", {"asignaciones": [
            {"fecha": "2026-12-15", "hora_inicio": "08:00", "horas": 8},
        ]}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_asignacion_aleatoria_respeta_dias_por_semana(self):
        employees = [self.create_employee(nombre=f"E{i}") for i in range(3)]

        response = self.api.post("/api/horarios/aleatorio/", {
            "mes": "2026-12",
            "empleados": [employee.id for employee in employees],
            "dias_semana": [0, 1, 2, 3, 4],
            "dias_por_semana": 3,
            "horas": 8,
            "hora_inicio": "07:00",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)

        with tenant_context(self.tenant_a.id):
            for employee in employees:
                shifts = WorkShift.objects.filter(employee=employee)
                self.assertTrue(all(shift.fecha.weekday() < 5 for shift in shifts))
                # Semana completa del 7 al 11 de diciembre: exactamente 3 días.
                self.assertEqual(shifts.filter(fecha__range=(date(2026, 12, 7), date(2026, 12, 11))).count(), 3)

    def test_parametros_invalidos(self):
        response = self.api.post("/api/horarios/aleatorio/", {"mes": "x", "dias_semana": []}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertTrue({"mes", "dias_semana", "horas", "hora_inicio", "empleados"} <= set(response.data["errors"]))
