from datetime import date, timedelta

from django.contrib.auth.models import User

from Employees.models import VacationRequest, WorkShift
from Employees.tests import TenantApiTestCase
from Tenancy.context import tenant_context
from Tenancy.models import TenantMembership

from .models import PermissionGroup


class PermissionTests(TenantApiTestCase):

    def create_user(self, username, tenant=None, secciones=(), grupos=(), employee=None):
        user = User.objects.create_user(username, password="x")
        membership = TenantMembership.objects.create(
            user=user, tenant=tenant or self.tenant_a, secciones=list(secciones), employee=employee
        )
        membership.grupos.set(grupos)
        return user

    def test_usuario_sin_secciones_no_accede_a_nada(self):
        api = self.client_for(self.create_user("nadie"), self.tenant_a)
        self.assertEqual(api.get("/api/empleados/").status_code, 403)
        self.assertEqual(api.get("/api/salarios/").status_code, 403)
        me = api.get("/api/auth/me/").data
        self.assertEqual(me["permisos"]["secciones"], [])
        self.assertFalse(me["permisos"]["administrador"])

    def test_seccion_asignada_al_usuario(self):
        api = self.client_for(self.create_user("rrhh", secciones=["empleados"]), self.tenant_a)
        self.assertEqual(api.get("/api/empleados/").status_code, 200)
        self.assertEqual(api.get("/api/vacaciones/").status_code, 200)
        self.assertEqual(api.get("/api/salarios/").status_code, 403)
        self.assertEqual(api.get("/api/users/").status_code, 403)

    def test_seccion_heredada_del_grupo(self):
        with tenant_context(self.tenant_a.id):
            grupo = PermissionGroup.objects.create(nombre="Liquidación", secciones=["sueldos"])
        api = self.client_for(self.create_user("liq", grupos=[grupo]), self.tenant_a)
        self.assertEqual(api.get("/api/salarios/").status_code, 200)
        # Solo lectura del listado de empleados, para elegir a quién liquidar
        self.assertEqual(api.get("/api/empleados/").status_code, 200)
        self.assertEqual(api.post("/api/empleados/", {}, format="json").status_code, 403)

    def test_usuarios_sin_admin_no_puede_crear_administradores(self):
        api = self.client_for(self.create_user("gestor", secciones=["usuarios"]), self.tenant_a)
        response = api.post("/api/users/", {"username": "x1", "password": "secreta", "is_staff": True}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("is_staff", response.data["errors"])
        self.assertEqual(api.patch(f"/api/users/{self.admin_a.id}/", {"first_name": "Z"}, format="json").status_code, 403)

    def test_crear_usuario_con_empleado_secciones_y_grupos(self):
        employee = self.create_employee()
        response = self.api.post("/api/permisos/grupos/", {"nombre": "Empleados", "secciones": ["portal"]}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        grupo_id = response.data["id"]

        response = self.api.post("/api/users/", {
            "username": "juan", "password": "secreta", "employee_id": employee.id,
            "secciones": ["inicio"], "grupos": [grupo_id],
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["employee"]["id"], employee.id)
        self.assertEqual(response.data["secciones_efectivas"], ["inicio", "portal"])

        # El mismo empleado no puede vincularse a dos usuarios
        response = self.api.post("/api/users/", {"username": "otro", "password": "secreta", "employee_id": employee.id}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("employee_id", response.data["errors"])

    def test_secciones_invalidas_y_grupo_de_otra_empresa(self):
        with tenant_context(self.tenant_b.id):
            ajeno = PermissionGroup.objects.create(nombre="B", secciones=["inicio"])
        response = self.api.post("/api/users/", {"username": "x2", "password": "secreta", "secciones": ["hackeo"]}, format="json")
        self.assertEqual(response.status_code, 400)
        response = self.api.post("/api/users/", {"username": "x3", "password": "secreta", "grupos": [ajeno.id]}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("grupos", response.data["errors"])

    def test_grupo_requiere_nombre_unico_y_secciones(self):
        self.assertEqual(self.api.post("/api/permisos/grupos/", {"nombre": "G", "secciones": []}, format="json").status_code, 400)
        self.assertEqual(self.api.post("/api/permisos/grupos/", {"nombre": "G", "secciones": ["inicio"]}, format="json").status_code, 201)
        self.assertEqual(self.api.post("/api/permisos/grupos/", {"nombre": "g", "secciones": ["inicio"]}, format="json").status_code, 400)


class PortalTests(TenantApiTestCase):

    def setUp(self):
        super().setUp()
        self.employee = self.create_employee()
        self.other = self.create_employee(nombre="Otro")
        self.user = User.objects.create_user("empleado", password="x")
        TenantMembership.objects.create(user=self.user, tenant=self.tenant_a, employee=self.employee, secciones=["portal"])
        self.portal = self.client_for(self.user, self.tenant_a)

    def test_ve_sus_datos_y_no_las_secciones_de_gestion(self):
        response = self.portal.get("/api/portal/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["employee"]["id"], self.employee.id)
        self.assertEqual(self.portal.get("/api/vacaciones/").status_code, 403)
        self.assertEqual(self.portal.get("/api/empleados/").status_code, 403)

    def test_solicita_y_cancela_sus_vacaciones(self):
        inicio = date.today() + timedelta(days=30)
        response = self.portal.post("/api/portal/vacaciones/", {
            "fecha_inicio": inicio.isoformat(), "fecha_fin": (inicio + timedelta(days=6)).isoformat(),
            # aunque mande otro empleado, se registra para el suyo
            "employee_id": self.other.id,
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["employee"]["id"], self.employee.id)
        self.assertEqual(response.data["estado"], "PENDIENTE")

        # El administrador la ve en su bandeja
        self.assertEqual(self.api.get("/api/vacaciones/?estado=PENDIENTE").data["count"], 1)

        cancel = self.portal.post(f"/api/portal/vacaciones/{response.data['id']}/cancelar/")
        self.assertEqual(cancel.status_code, 200)
        self.assertEqual(cancel.data["estado"], "CANCELADA")

    def test_no_cancela_solicitudes_ajenas_ni_aprobadas(self):
        with tenant_context(self.tenant_a.id):
            ajena = VacationRequest.objects.create(employee=self.other, fecha_inicio=date(2030, 1, 1), fecha_fin=date(2030, 1, 2), dias=2)
            aprobada = VacationRequest.objects.create(employee=self.employee, fecha_inicio=date(2030, 2, 1), fecha_fin=date(2030, 2, 2), dias=2, estado="APROBADA")
        self.assertEqual(self.portal.post(f"/api/portal/vacaciones/{ajena.id}/cancelar/").status_code, 404)
        self.assertEqual(self.portal.post(f"/api/portal/vacaciones/{aprobada.id}/cancelar/").status_code, 400)

    def test_usuario_sin_empleado_vinculado(self):
        user = User.objects.create_user("suelto", password="x")
        TenantMembership.objects.create(user=user, tenant=self.tenant_a, secciones=["portal"])
        self.assertEqual(self.client_for(user, self.tenant_a).get("/api/portal/").status_code, 404)

    def test_horarios_propios(self):
        with tenant_context(self.tenant_a.id):
            WorkShift.objects.create(employee=self.employee, fecha=date(2026, 12, 2), hora_inicio="08:00", horas=8)
            WorkShift.objects.create(employee=self.other, fecha=date(2026, 12, 2), hora_inicio="08:00", horas=8)
        response = self.portal.get("/api/portal/horarios/?mes=2026-12")
        self.assertEqual(len(response.data["shifts"]), 1)


class ClearScheduleMonthTests(TenantApiTestCase):

    def test_limpia_solo_el_mes_indicado(self):
        employee = self.create_employee()
        with tenant_context(self.tenant_a.id):
            for fecha in (date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 1)):
                WorkShift.objects.create(employee=employee, fecha=fecha, hora_inicio="08:00", horas=8)
        response = self.api.delete("/api/horarios/?mes=2026-12")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["eliminados"], 2)
        self.assertEqual(WorkShift.all_tenants.count(), 1)
        self.assertEqual(self.api.delete("/api/horarios/").status_code, 400)
