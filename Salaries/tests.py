import io
import shutil
import tempfile
import zipfile

from datetime import date
from decimal import Decimal
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import override_settings

from Employees.tests import TenantApiTestCase
from Tenancy.context import tenant_context

from .models import Salary, SalaryPeriod
from .operations import CalcularImportes
from .validation import (
    DatosLiquidacion,
    ReglaObligatoriosYFormato,
    ReglaPeriodoHabilitado,
    ReglaRelacionVigente,
    ReglaSinDuplicado,
    ReglaValidacion,
    ValidarLiquidacion,
)


MEDIA = tempfile.mkdtemp(prefix="omega-test-media-")


def periodo_actual():
    hoy = date.today()
    return f"{hoy.year}-{hoy.month:02d}"


def periodo_anterior():
    hoy = date.today()
    anio, mes = (hoy.year - 1, 12) if hoy.month == 1 else (hoy.year, hoy.month - 1)
    return f"{anio}-{mes:02d}"


@override_settings(MEDIA_ROOT=MEDIA)
class SalaryTestCase(TenantApiTestCase):

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.employee = self.create_employee()

    def datos(self, **extra):
        data = {
            "employee_id": self.employee.id,
            "periodo": periodo_actual(),
            "importe_recibo": "500000",
            "ajuste_efectivo": "20000",
            "moneda": "ARS",
        }
        data.update(extra)
        return data


class CadenaDeValidacionTests(SalaryTestCase):
    """Chain of Responsibility: orden, corte y continuidad."""

    def validar(self, **extra):
        with tenant_context(self.tenant_a.id):
            return ValidarLiquidacion().validar(DatosLiquidacion(entrada=self.datos(**extra)))

    def test_la_cadena_respeta_el_orden_de_cu_002_009(self):
        regla = ValidarLiquidacion().primera
        orden = []

        while regla:
            orden.append(type(regla))
            regla = regla.siguiente

        self.assertEqual(
            orden,
            [ReglaObligatoriosYFormato, ReglaSinDuplicado, ReglaRelacionVigente, ReglaPeriodoHabilitado],
        )

    def test_datos_validos_devuelven_lista_vacia(self):
        self.assertEqual(self.validar(), [])

    def test_obligatorios_informa_todos_los_campos_y_corta_la_cadena(self):
        with mock.patch.object(ReglaSinDuplicado, "verificar", return_value=[]) as siguiente:
            motivos = self.validar(importe_recibo="", moneda="EUR", fecha_pago_prevista="31/12")

        self.assertEqual({m.campo for m in motivos}, {"importe_recibo", "moneda", "fecha_pago_prevista"})
        self.assertTrue(all(m.regla == "obligatorios_y_formato" for m in motivos))
        siguiente.assert_not_called()

    def test_descuentos_no_pueden_superar_el_recibo(self):
        motivos = self.validar(importe_recibo="100", descuentos=[{"descripcion": "Anticipo", "importe": "150"}])
        self.assertEqual(motivos[0].campo, "descuentos")

    def test_duplicado_corta_antes_de_relacion_y_periodo(self):
        with tenant_context(self.tenant_a.id):
            Salary.objects.create(employee=self.employee, periodo=date.today().replace(day=1))

        with mock.patch.object(ReglaRelacionVigente, "verificar", return_value=[]) as siguiente:
            motivos = self.validar()

        self.assertEqual([m.regla for m in motivos], ["sin_duplicado"])
        siguiente.assert_not_called()

    def test_relacion_no_vigente_por_baja(self):
        with tenant_context(self.tenant_a.id):
            self.employee.fecha_baja = date(2020, 3, 10)
            self.employee.save()

        motivos = self.validar(periodo="2020-04")
        self.assertEqual(motivos[0].regla, "relacion_vigente")
        self.assertIn("dado de baja", motivos[0].mensaje)
        # El mes de la baja todavía se puede liquidar
        self.assertEqual(self.validar(periodo="2020-03"), [])

    def test_relacion_no_vigente_antes_del_ingreso(self):
        motivos = self.validar(periodo="2009-12")
        self.assertEqual(motivos[0].regla, "relacion_vigente")
        self.assertIn("ingresó", motivos[0].mensaje)

    def test_periodo_cerrado_o_futuro(self):
        with tenant_context(self.tenant_a.id):
            SalaryPeriod.objects.create(periodo=date.today().replace(day=1), cerrado=True)

        motivos = self.validar()
        self.assertEqual(motivos[0].regla, "periodo_habilitado")
        self.assertIn("cerrado", motivos[0].mensaje)

        motivos = self.validar(periodo=f"{date.today().year + 1}-{date.today().month:02d}")
        self.assertEqual(motivos[0].regla, "periodo_habilitado")

    def test_una_regla_nueva_se_suma_sin_tocar_las_demas(self):
        class ReglaTopeEmbargos(ReglaValidacion):
            nombre = "tope_embargos"

            def verificar(self, datos):
                return [self.motivo("Tope superado")] if datos.embargos else []

        class ValidarConTope(ValidarLiquidacion):
            def armarCadena(self):
                primera = super().armarCadena()
                regla = primera
                while regla.siguiente:
                    regla = regla.siguiente
                regla.enlazar(ReglaTopeEmbargos())
                return primera

        embargo = {"beneficiary_name": "Juzgado", "importe": "1000"}

        with tenant_context(self.tenant_a.id):
            motivos = ValidarConTope().validar(DatosLiquidacion(entrada=self.datos(embargos=[embargo])))

        self.assertEqual([m.regla for m in motivos], ["tope_embargos"])


class CalcularImportesTests(SalaryTestCase):

    def test_formula_de_cu_002_008(self):
        importes = CalcularImportes.calcular(
            Decimal("500000"),
            Decimal("20000"),
            adicionales=[{"importe": Decimal("15000")}, {"importe": Decimal("5000")}],
            descuentos=[{"importe": Decimal("30000")}],
            embargos=[{"importe": Decimal("40000")}],
        )
        self.assertEqual(importes.importe_final, Decimal("510000"))
        # El embargo no vuelve a descontarse: solo suma a la salida de la empresa
        self.assertEqual(importes.salida_empresa, Decimal("550000"))

    def test_sin_conceptos_cuenta_como_cero(self):
        importes = CalcularImportes.calcular(Decimal("100"), Decimal("0"))
        self.assertEqual(importes.importe_final, Decimal("100"))


class EmpleadosDelPeriodoTests(SalaryTestCase):

    def test_lista_los_vigentes_en_el_periodo_como_la_validacion(self):
        ingreso_posterior = self.create_employee(nombre="Ana", apellido="Nueva", fecha_ingreso=date(2026, 8, 18))
        baja_en_el_mes = self.create_employee(nombre="Luis", apellido="Saliente", fecha_baja=date(2026, 6, 14))
        baja_anterior = self.create_employee(nombre="Eva", apellido="Antigua", fecha_baja=date(2026, 5, 31))

        def ids(periodo):
            response = self.api.get(f"/api/salarios/?periodo={periodo}")
            self.assertEqual(response.status_code, 200, response.data)
            return {row["employee"]["id"] for row in response.data["employees"]}

        junio = ids("2026-06")
        self.assertIn(self.employee.id, junio)
        self.assertIn(baja_en_el_mes.id, junio)  # trabajó del 1 al 13: se liquida
        self.assertNotIn(baja_anterior.id, junio)
        self.assertNotIn(ingreso_posterior.id, junio)
        self.assertIn(ingreso_posterior.id, ids("2026-08"))

        # Si ya tiene una liquidación del período, se sigue mostrando.
        with tenant_context(self.tenant_a.id):
            Salary.objects.create(employee=baja_anterior, periodo=date(2026, 6, 1), importe_recibo=Decimal("10"))
        self.assertIn(baja_anterior.id, ids("2026-06"))


class LiquidarSueldoApiTests(SalaryTestCase):

    def test_registra_liquidacion_completa_en_una_sola_operacion(self):
        payload = self.datos(
            observaciones="Incluye aguinaldo proporcional",
            descuentos=[{"descripcion": "Anticipo", "importe": "30000"}],
            adicionales=[{"descripcion": "Bono", "importe": "15000"}],
            embargos=[{"type": "EMBARGO", "beneficiary_name": "Juzgado 3", "importe": "40000"}],
        )
        response = self.api.post("/api/salarios/", payload, format="json")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["importes"]["importe_final"], "505000.00")
        self.assertEqual(response.data["importe_final"], "505000.00")
        self.assertEqual(len(response.data["discounts"]), 1)
        self.assertEqual(len(response.data["additionals"]), 1)
        self.assertEqual(len(response.data["garnishments"]), 1)
        self.assertEqual(response.data["observaciones"], "Incluye aguinaldo proporcional")

    def test_multipart_con_documentos(self):
        import json

        response = self.api.post("/api/salarios/", {
            "datos": json.dumps(self.datos()),
            "comprobante": SimpleUploadedFile("transferencia.pdf", b"%PDF-1.4", content_type="application/pdf"),
            "archivos": [SimpleUploadedFile("recibo.jpg", b"img", content_type="image/jpeg")],
        }, format="multipart")

        self.assertEqual(response.status_code, 201, response.data)
        tipos = sorted(item["tipo"] for item in response.data["documents"])
        self.assertEqual(tipos, ["COMPROBANTE", "OTRO"])

        documento = response.data["documents"][0]
        descarga = self.api.get(f"/api/salarios/{response.data['id']}/documentos/{documento['id']}/")
        self.assertEqual(descarga.status_code, 200)

    def test_comprobante_que_no_es_pdf_se_rechaza(self):
        import json

        response = self.api.post("/api/salarios/", {
            "datos": json.dumps(self.datos()),
            "comprobante": SimpleUploadedFile("transferencia.png", b"x", content_type="image/png"),
        }, format="multipart")

        self.assertEqual(response.status_code, 400)
        self.assertIn("comprobante", response.data["errors"])

    def test_rechazo_devuelve_la_regla_y_sus_motivos(self):
        response = self.api.post("/api/salarios/", self.datos(importe_recibo="-5"), format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["regla"], "obligatorios_y_formato")
        self.assertIn("importe_recibo", response.data["errors"])

        self.assertEqual(self.api.post("/api/salarios/", self.datos(), format="json").status_code, 201)
        response = self.api.post("/api/salarios/", self.datos(), format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["regla"], "sin_duplicado")

    def test_error_al_guardar_no_deja_registros_parciales(self):
        payload = self.datos(descuentos=[{"descripcion": "Anticipo", "importe": "10"}])

        with mock.patch("Salaries.operations.SalaryDiscount.objects.bulk_create", side_effect=DatabaseError("x")):
            response = self.api.post("/api/salarios/", payload, format="json")

        self.assertEqual(response.status_code, 500)

        with tenant_context(self.tenant_a.id):
            self.assertFalse(Salary.objects.exists())

    def test_modificar_usa_la_misma_cadena(self):
        salary_id = self.api.post("/api/salarios/", self.datos(), format="json").data["id"]
        response = self.api.patch(f"/api/salarios/{salary_id}/", {"recibo_firmado": True}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["errors"]["recibo_firmado"][:13], "Para marcar e")

        response = self.api.patch(f"/api/salarios/{salary_id}/", {"recibo_entregado": True, "recibo_firmado": True}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        # Cambiar solo un dato no choca con su propia liquidación
        self.assertTrue(response.data["recibo_firmado"])

    def test_periodo_cerrado_bloquea_cambios_y_se_puede_reabrir(self):
        salary_id = self.api.post("/api/salarios/", self.datos(periodo=periodo_anterior()), format="json").data["id"]

        response = self.api.post(f"/api/salarios/periodos/{periodo_anterior()}/", {"cerrado": True}, format="json")
        self.assertTrue(response.data["cerrado"])
        self.assertTrue(self.api.get(f"/api/salarios/?periodo={periodo_anterior()}").data["estado_periodo"]["cerrado"])

        self.assertEqual(self.api.patch(f"/api/salarios/{salary_id}/", {"observaciones": "x"}, format="json").status_code, 400)
        self.assertEqual(self.api.post(f"/api/salarios/{salary_id}/adicionales/", {"descripcion": "a", "importe": "1"}, format="json").status_code, 409)
        self.assertEqual(self.api.delete(f"/api/salarios/{salary_id}/").status_code, 409)
        # Lectura sigue disponible
        self.assertEqual(self.api.get(f"/api/salarios/{salary_id}/").status_code, 200)

        self.api.post(f"/api/salarios/periodos/{periodo_anterior()}/", {"cerrado": False}, format="json")
        self.assertEqual(self.api.patch(f"/api/salarios/{salary_id}/", {"observaciones": "x"}, format="json").status_code, 200)

    def test_cierre_de_periodo_es_por_empresa(self):
        self.api.post(f"/api/salarios/periodos/{periodo_actual()}/", {"cerrado": True}, format="json")

        with tenant_context(self.tenant_b.id):
            self.assertFalse(SalaryPeriod.esta_cerrado(date.today().replace(day=1)))


class ExportarResumenTests(SalaryTestCase):

    def setUp(self):
        super().setUp()
        self.api.post("/api/salarios/", self.datos(
            descuentos=[{"descripcion": "Anticipo", "importe": "1000"}],
        ), format="json")
        otro = self.create_employee(nombre="Ana", apellido="Pérez", gremio="UOCRA")
        self.api.post("/api/salarios/", self.datos(employee_id=otro.id, importe_recibo="300000"), format="json")

    def test_exporta_xlsx_con_filas_y_totales(self):
        response = self.api.get(f"/api/salarios/exportar/?periodo={periodo_actual()}&formato=xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertIn("liquidaciones-", response["Content-Disposition"])

        with zipfile.ZipFile(io.BytesIO(response.content)) as archivo:
            hoja = archivo.read("xl/worksheets/sheet1.xml").decode()

        self.assertIn("Pérez, Ana", hoja)
        self.assertIn("Gómez, Juan", hoja)
        self.assertIn("<v>839000.00</v>", hoja)  # 519000 + 320000

    def test_exporta_pdf_respetando_filtros(self):
        response = self.api.get(f"/api/salarios/exportar/?periodo={periodo_actual()}&formato=pdf&gremio=UOCRA")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF-1.4"))
        self.assertIn("P\xe9rez, Ana".encode("latin-1"), response.content)
        self.assertNotIn(b"Juan", response.content)

    def test_sin_datos_para_exportar(self):
        response = self.api.get("/api/salarios/exportar/?periodo=2015-01&formato=pdf")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.api.get(f"/api/salarios/exportar/?periodo={periodo_actual()}&formato=doc").status_code, 400)
