import os
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from rest_framework.test import APIClient

from Tenancy.models import Tenant, TenantMembership
from Users.models import PermissionGroup

User = get_user_model()


@mock.patch.dict(os.environ, {"OMEGA_ADMIN_PASSWORD": "clave-segura"})
class CrearEmpresaTests(TestCase):

    def crear(self, *args):
        call_command("crear_empresa", *args, stdout=StringIO())

    def test_crea_empresa_grupos_y_admin_que_puede_entrar_por_su_subdominio(self):
        self.crear("--nombre", "Transportes Sur", "--slug", "transur", "--admin", "admin.transur")

        empresa = Tenant.objects.get(slug="transur")
        self.assertEqual(empresa.domain, "transur.omegasm.com.ar")
        self.assertEqual(
            set(PermissionGroup.all_tenants.filter(tenant=empresa).values_list("nombre", flat=True)),
            {"Empleados", "Administración"},
        )
        self.assertTrue(TenantMembership.objects.filter(user__username="admin.transur", tenant=empresa).exists())

        cliente = APIClient(SERVER_NAME="transur.omegasm.com.ar")
        respuesta = cliente.post("/api/auth/login/", {"username": "admin.transur", "password": "clave-segura"}, format="json")
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertEqual(respuesta.data["tenant"]["slug"], "transur")

        # El mismo usuario no tiene acceso a otra empresa.
        Tenant.objects.create(name="Otra", slug="otra", domain="otra.omegasm.com.ar", database_alias="default")
        otra = APIClient(SERVER_NAME="otra.omegasm.com.ar")
        respuesta = otra.post("/api/auth/login/", {"username": "admin.transur", "password": "clave-segura"}, format="json")
        self.assertEqual(respuesta.status_code, 403)

    def test_usuario_existente_recibe_acceso_sin_cambiar_su_clave(self):
        existente = User.objects.create_user("contador", password="la-de-siempre")
        self.crear("--nombre", "Estudio", "--slug", "estudio", "--admin", "contador")

        existente.refresh_from_db()
        self.assertTrue(existente.check_password("la-de-siempre"))
        membresia = TenantMembership.objects.get(user=existente, tenant__slug="estudio")
        self.assertEqual([g.nombre for g in membresia.grupos.all()], ["Administración"])

    def test_rechaza_slug_invalido_o_repetido(self):
        with self.assertRaises(CommandError):
            self.crear("--nombre", "X", "--slug", "Con Espacios")
        self.crear("--nombre", "Sur", "--slug", "sur")
        with self.assertRaises(CommandError):
            self.crear("--nombre", "Sur 2", "--slug", "sur")
        self.assertEqual(Tenant.objects.filter(slug="sur").count(), 1)
