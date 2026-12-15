import io
import zipfile

from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User

from Employees.models import EmployeeGroup
from Employees.tests import TenantApiTestCase
from Expenses.models import Expense
from Loans.models import Loan
from Salaries.models import Salary, SalaryAdditional
from Tenancy.context import tenant_context
from Tenancy.models import TenantMembership
from VatRefunds.models import VatBeneficiary, VatRefundDetail

from .composite import GrupoImportes, RegistroAdministrativo
from .services import (
    AgruparPorPeriodo,
    CompararPeriodos,
    DesglosarVariacion,
    FiltrosDashboard,
    construir_dashboard,
)


class RegistroFalso(RegistroAdministrativo):
    """Hoja en memoria para probar el patrón sin tocar la base."""

    rubro_dashboard = "gastos"

    def __init__(self, pk, importe, periodo, componente=None, moneda="ARS"):
        self.pk, self.importe, self.periodo, self.componente, self.moneda = pk, Decimal(importe), periodo, componente, moneda

    def importeComputable(self):
        return self.importe

    def monedaComputable(self):
        return self.moneda

    def periodoComputable(self):
        return self.periodo

    def componenteComputable(self):
        return self.componente

    def descripcion(self):
        return f"Registro {self.pk}"


AGO, SEP = date(2026, 8, 1), date(2026, 9, 1)


class CompositeTests(TenantApiTestCase):

    def test_grupo_responde_la_misma_interfaz_que_sus_hojas(self):
        a = RegistroFalso(1, "100", AGO)
        b = RegistroFalso(2, "50", AGO, moneda="USD")
        interno = GrupoImportes("x", "Interno")
        interno.agregar(RegistroFalso(3, "25", AGO))
        raiz = GrupoImportes("r", "Raíz")
        for hijo in (a, b, interno):
            raiz.agregar(hijo)

        self.assertEqual(a.importePorMoneda(), {"ARS": Decimal("100")})
        self.assertEqual(raiz.importePorMoneda(), {"ARS": Decimal("125"), "USD": Decimal("50")})
        self.assertEqual(GrupoImportes("v", "Vacío").importePorMoneda(), {})
        self.assertEqual(len(raiz.obtenerHijos()), 3)
        # Variante segura: las hojas no aceptan hijos
        self.assertFalse(hasattr(a, "agregar"))

    def test_arbol_periodo_rubro_componente_registros(self):
        registros = [
            RegistroFalso(1, "100", AGO, ("categoria:SERVICIOS", "Servicios")),
            RegistroFalso(2, "40", AGO, ("categoria:SERVICIOS", "Servicios")),
            RegistroFalso(3, "10", AGO),  # sin componente: cuelga del rubro
            RegistroFalso(4, "70", SEP, ("categoria:IMPUESTOS", "Impuestos")),
        ]
        arbol = AgruparPorPeriodo().armar(registros)
        rubro = arbol.rubro(AGO, "gastos")

        self.assertEqual(arbol.periodos_ordenados(), [AGO, SEP])
        self.assertEqual(rubro.importePorMoneda(), {"ARS": Decimal("150")})
        self.assertEqual([h.descripcion() for h in rubro.obtenerHijos()], ["Servicios", "Registro 3"])
        self.assertEqual(arbol.periodo(AGO).importePorMoneda(), rubro.importePorMoneda())
        # Un rubro sin registros en el período vale {}
        self.assertEqual(arbol.rubro(SEP, "sueldos").importePorMoneda(), {})

    def test_comparar_sin_saber_si_es_grupo_o_registro(self):
        grupo = GrupoImportes("g", "G")
        grupo.agregar(RegistroFalso(1, "150", SEP))
        variacion = CompararPeriodos().comparar(grupo, RegistroFalso(2, "100", AGO))["ARS"]

        self.assertEqual(variacion["diferencia"], Decimal("50"))
        self.assertEqual(variacion["porcentaje"], Decimal("50.00"))

        sin_base = CompararPeriodos().comparar(grupo, GrupoImportes("v", "V"))["ARS"]
        self.assertIsNone(sin_base["porcentaje"])  # flujo 5a

    def test_desglose_suma_igual_al_total(self):
        registros = [
            RegistroFalso(1, "100", AGO, ("categoria:SERVICIOS", "Servicios")),
            RegistroFalso(2, "30", AGO, ("categoria:VARIOS", "Varios")),
            RegistroFalso(3, "180", SEP, ("categoria:SERVICIOS", "Servicios")),
            RegistroFalso(4, "20", SEP, ("categoria:IMPUESTOS", "Impuestos")),
        ]
        arbol = AgruparPorPeriodo().armar(registros)
        componentes, total = DesglosarVariacion().desglosar(arbol.rubro(SEP, "gastos"), arbol.rubro(AGO, "gastos"))

        diferencias = {c["descripcion"]: c["variaciones"]["ARS"]["diferencia"] for c in componentes}
        self.assertEqual(diferencias, {"Servicios": Decimal("80"), "Impuestos": Decimal("20"), "Varios": Decimal("-30")})
        self.assertEqual(sum(diferencias.values()), total["ARS"]["diferencia"])
        self.assertEqual(total["ARS"]["diferencia"], Decimal("70"))


class DashboardApiTests(TenantApiTestCase):

    def setUp(self):
        super().setUp()

        with tenant_context(self.tenant_a.id):
            self.grupo = EmployeeGroup.objects.create(nombre="Puerto")
        self.juan = self.create_employee(group=self.grupo)
        self.ana = self.create_employee(nombre="Ana", apellido="Pérez")

        with tenant_context(self.tenant_a.id):
            for empleado, periodo, recibo in (
                (self.juan, AGO, "1000"), (self.juan, SEP, "1500"), (self.ana, SEP, "800"),
            ):
                Salary.objects.create(employee=empleado, periodo=periodo, importe_recibo=Decimal(recibo))

            anulada = Salary.objects.create(employee=self.ana, periodo=AGO, importe_recibo=Decimal("9999"), anulado=True)
            SalaryAdditional.objects.create(salary=anulada, descripcion="x", importe=Decimal("1"))

            beneficiario = VatBeneficiary.objects.create(nombre="Luis", apellido="Gil", delivery_method="EFECTIVO", employee=self.juan)
            VatRefundDetail.objects.create(beneficiary=beneficiario, period=AGO, amount=Decimal("300"))

            Loan.objects.create(person_type="EXTERNO", external_name="Proveedor", total_amount=Decimal("500"),
                                delivery_date=date(2026, 9, 10), first_installment_period=SEP, installment_count=2)
            Expense.objects.create(period=AGO, category="SERVICIOS", description="Luz", amount=Decimal("200"))
            Expense.objects.create(period=SEP, category="VARIOS", description="Viático", amount=Decimal("50"), employee=self.juan)

    def rubro(self, data, clave):
        return next(r for r in data["rubros"] if r["clave"] == clave)

    def test_historico_sin_filtros_incluye_toda_la_empresa(self):
        data = self.api.get("/api/dashboard/").data

        self.assertEqual(data["periodos"], ["2026-08", "2026-09"])
        sueldos = self.rubro(data, "sueldos")
        self.assertEqual([p["importes"] for p in sueldos["serie"]], [{"ARS": "1000.00"}, {"ARS": "2300.00"}])
        self.assertEqual(sueldos["kpi"]["variaciones"]["ARS"]["porcentaje"], "130.00")
        self.assertEqual(self.rubro(data, "gastos")["total"], {"ARS": "250.00"})
        self.assertEqual(self.rubro(data, "prestamos")["total"], {"ARS": "500.00"})
        # Reintegros solo en agosto: no hay período anterior para comparar (flujo 3a)
        self.assertIsNone(self.rubro(data, "reintegros")["kpi"]["variaciones"])

    def test_filtro_por_grupo_excluye_registros_sin_empleado(self):
        data = self.api.get(f"/api/dashboard/?grupo={self.grupo.id}").data

        self.assertEqual(self.rubro(data, "sueldos")["total"], {"ARS": "2500.00"})
        self.assertEqual(self.rubro(data, "gastos")["total"], {"ARS": "50.00"})
        self.assertEqual(self.rubro(data, "reintegros")["total"], {"ARS": "300.00"})
        self.assertFalse(self.rubro(data, "prestamos")["con_datos"])  # externo
        self.assertEqual(data["filtros_descripcion"], ["Grupo: Puerto"])

    def test_sin_coincidencias(self):
        data = self.api.get(f"/api/dashboard/?grupo={self.grupo.id}&empleado={self.ana.id}").data
        self.assertTrue(data["sin_coincidencias"])
        self.assertEqual(self.api.get("/api/dashboard/?grupo=abc").status_code, 400)

    def test_desglose_y_movimientos_coinciden_con_el_kpi(self):
        data = self.api.get("/api/dashboard/desglose/?rubro=sueldos&periodo=2026-09").data
        self.assertEqual(data["anterior"], "2026-08")
        self.assertEqual(data["total"]["ARS"]["diferencia"], "1300.00")
        self.assertEqual(
            {c["descripcion"]: c["variaciones"]["ARS"]["diferencia"] for c in data["componentes"]},
            {"Gómez, Juan": "500.00", "Pérez, Ana": "800.00"},
        )

        data = self.api.get("/api/dashboard/movimientos/?rubro=gastos&periodo=2026-08").data
        self.assertEqual(data["total"], {"ARS": "200.00"})
        self.assertEqual([m["concepto"] for m in data["movimientos"]], ["Luz"])
        self.assertEqual(self.api.get("/api/dashboard/movimientos/?rubro=otro&periodo=2026-08").status_code, 400)

    def test_exportar_pdf_y_xlsx(self):
        pdf = self.api.get("/api/dashboard/exportar/?formato=pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF-1.4"))

        xlsx = self.api.get(f"/api/dashboard/exportar/?formato=xlsx&grupo={self.grupo.id}")
        with zipfile.ZipFile(io.BytesIO(xlsx.content)) as libro:
            hoja = libro.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn("Grupo: Puerto", hoja)
            self.assertIn("xl/worksheets/sheet2.xml", libro.namelist())

        self.assertEqual(self.api.get("/api/dashboard/exportar/?formato=pdf&desde=2020-01&hasta=2020-02").status_code, 404)

    def test_requiere_la_seccion_dashboard(self):
        user = User.objects.create_user("lector", password="x")
        TenantMembership.objects.create(user=user, tenant=self.tenant_a, secciones=["sueldos"])
        self.assertEqual(self.client_for(user, self.tenant_a).get("/api/dashboard/").status_code, 403)

        TenantMembership.objects.filter(user=user).update(secciones=["dashboard"])
        self.assertEqual(self.client_for(user, self.tenant_a).get("/api/dashboard/").status_code, 200)

    def test_datos_de_otra_empresa_no_aparecen(self):
        otro = self.create_employee(tenant=self.tenant_b)
        with tenant_context(self.tenant_b.id):
            Salary.objects.create(employee=otro, periodo=AGO, importe_recibo=Decimal("777"))

        data = self.api.get("/api/dashboard/").data
        self.assertEqual(self.rubro(data, "sueldos")["serie"][0]["importes"], {"ARS": "1000.00"})


class VinculoEmpleadoTests(TenantApiTestCase):
    """Gastos y beneficiarios de IVA pueden vincularse a un empleado (alimenta los filtros del CU-003)."""

    def test_gasto_con_empleado_aparece_al_filtrar(self):
        juan = self.create_employee()
        datos = {"period": "2026-08", "category": "VARIOS", "description": "Viático", "amount": "120", "payment_method": "TRANSFERENCIA"}

        creado = self.api.post("/api/gastos/", {**datos, "employee_id": juan.id}, format="json")
        self.assertEqual(creado.status_code, 201, creado.data)
        self.assertEqual(creado.data["employee"]["id"], juan.id)

        data = self.api.get(f"/api/dashboard/?empleado={juan.id}").data
        gastos = next(r for r in data["rubros"] if r["clave"] == "gastos")
        self.assertEqual(gastos["total"], {"ARS": "120.00"})

        quitado = self.api.patch(f"/api/gastos/{creado.data['id']}/", {"employee_id": None}, format="json")
        self.assertIsNone(quitado.data["employee"])
        self.assertEqual(self.api.post("/api/gastos/", {**datos, "employee_id": 9999}, format="json").status_code, 400)

    def test_beneficiario_vinculado_y_otra_empresa_rechazada(self):
        juan = self.create_employee()
        ajeno = self.create_employee(tenant=self.tenant_b)

        creado = self.api.post("/api/reintegros-iva/beneficiarios/", {
            "nombre": "Luis", "apellido": "Gil", "delivery_method": "EFECTIVO", "employee_id": juan.id,
        }, format="json")
        self.assertEqual(creado.status_code, 201, creado.data)
        self.assertEqual(creado.data["employee"]["nombre"], f"{juan.apellido}, {juan.nombre}")

        rechazado = self.api.patch(f"/api/reintegros-iva/beneficiarios/{creado.data['id']}/", {"employee_id": ajeno.id}, format="json")
        self.assertEqual(rechazado.status_code, 400)

    def test_opciones_de_empleados_con_permiso_de_gastos(self):
        self.create_employee()
        user = User.objects.create_user("gastos", password="x")
        TenantMembership.objects.create(user=user, tenant=self.tenant_a, secciones=["gastos"])

        respuesta = self.client_for(user, self.tenant_a).get("/api/empleados/opciones/")
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(len(respuesta.data["employees"]), 1)
        self.assertEqual(self.client_for(user, self.tenant_a).get("/api/empleados/").status_code, 403)
