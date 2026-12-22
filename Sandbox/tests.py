import json

from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User

from Employees.models import EmployeeGroup, EmployeePosition
from Employees.tests import TenantApiTestCase
from Expenses.models import Expense
from Salaries.models import Salary
from Tenancy.context import tenant_context
from Tenancy.models import TenantMembership

from .ia import AsistenteDemorado, AsistenteNoDisponible, IAsistenteIA, OllamaAdapter
from .models import Scenario

AGO = date(2026, 8, 1)


class AsistenteFalso(IAsistenteIA):
    """Otro 'proveedor' que cumple la interfaz objetivo: los clientes no notan la diferencia."""

    def __init__(self, propuesta=None, explicacion="", falla=False, demora=False):
        self.propuesta, self.explicacion, self.falla, self.demora = propuesta, explicacion, falla, demora
        self.contextos = []

    def generarPropuesta(self, instruccion, contexto):
        if self.demora:
            raise AsistenteDemorado("La asistencia de IA tardó demasiado en responder.")
        if self.falla:
            raise AsistenteNoDisponible("La asistencia de IA no está disponible en este momento.")
        self.contextos.append(contexto)
        return json.dumps(self.propuesta)

    def generarExplicacion(self, contexto):
        if self.falla:
            raise AsistenteNoDisponible("La asistencia de IA no está disponible en este momento.")
        self.contextos.append(contexto)
        return self.explicacion


class ClienteOllamaFalso:
    """Imita ollama.Client para probar el adaptador sin servidor."""

    def __init__(self, contenido="hola", error=None):
        self.contenido, self.error, self.llamadas = contenido, error, []

    def chat(self, **kwargs):
        self.llamadas.append(kwargs)
        if self.error:
            raise self.error
        return {"message": {"role": "assistant", "content": self.contenido}}


class OllamaAdapterTests(TenantApiTestCase):

    def test_traduce_ida_y_vuelta(self):
        cliente = ClienteOllamaFalso(contenido="  texto generado  ")
        adaptador = OllamaAdapter(cliente=cliente, modelo="modelo-x")

        self.assertEqual(adaptador.generarExplicacion({"hechos": ["a"]}), "texto generado")
        llamada = cliente.llamadas[0]
        self.assertEqual(llamada["model"], "modelo-x")
        self.assertEqual([m["role"] for m in llamada["messages"]], ["system", "user"])
        self.assertIn('"hechos"', llamada["messages"][1]["content"])

        adaptador.generarPropuesta("subir sueldos", {})
        self.assertIsInstance(cliente.llamadas[1]["format"], dict)  # salida estructurada
        self.assertIn("subir sueldos", cliente.llamadas[1]["messages"][1]["content"])

    def test_errores_de_la_libreria_se_traducen_al_dominio(self):
        for error in (ConnectionError("refused"), TimeoutError("timed out"), RuntimeError("model not found")):
            with self.assertRaises(AsistenteNoDisponible):
                OllamaAdapter(cliente=ClienteOllamaFalso(error=error)).generarExplicacion({})

    def test_la_demora_se_distingue_de_la_falta_de_ia(self):
        with self.assertRaises(AsistenteDemorado):
            OllamaAdapter(cliente=ClienteOllamaFalso(error=TimeoutError("timed out"))).generarPropuesta("x", {})
        try:
            OllamaAdapter(cliente=ClienteOllamaFalso(error=ConnectionError("refused"))).generarPropuesta("x", {})
        except AsistenteNoDisponible as exc:
            self.assertNotIsInstance(exc, AsistenteDemorado)

    def test_mantiene_el_modelo_cargado_y_precalienta_las_instrucciones(self):
        cliente = ClienteOllamaFalso()
        adaptador = OllamaAdapter(cliente=cliente, modelo="modelo-x")

        adaptador.precalentar()
        adaptador.generarPropuesta("subir sueldos", {})

        precalentado, real = cliente.llamadas
        self.assertEqual(precalentado["messages"][0], real["messages"][0])  # mismo prefijo: Ollama lo reutiliza
        self.assertTrue(real["keep_alive"])

    def test_precalentar_no_falla_si_la_ia_no_esta(self):
        OllamaAdapter(cliente=ClienteOllamaFalso(error=ConnectionError("refused"))).precalentar()


class SandboxApiTests(TenantApiTestCase):

    def setUp(self):
        super().setUp()
        self.juan = self.create_employee()
        self.ana = self.create_employee(nombre="Ana", apellido="Pérez")

        with tenant_context(self.tenant_a.id):
            self.s_juan = Salary.objects.create(employee=self.juan, periodo=AGO, importe_recibo=Decimal("1000"))
            self.s_ana = Salary.objects.create(employee=self.ana, periodo=AGO, importe_recibo=Decimal("500"))
            Salary.objects.create(employee=self.ana, periodo=date(2026, 7, 1), importe_recibo=Decimal("1"), anulado=True)
            self.gasto = Expense.objects.create(period=AGO, category="SERVICIOS", description="Luz", amount=Decimal("200"))

        data = self.api.get("/api/sandbox/base/?periodo=2026-08").data
        self.base, self.token = data["base"], data["token"]

    def simular(self, configuracion):
        return self.api.post("/api/sandbox/simular/", {"token": self.token, "configuracion": configuracion}, format="json")

    def con_grupo_y_puesto(self):
        """Juan queda en el grupo Taller con puesto Chofer; Ana sin grupo ni puesto. Vuelve a obtener la base."""
        with tenant_context(self.tenant_a.id):
            self.juan.group = EmployeeGroup.objects.create(nombre="Taller")
            self.juan.position = EmployeePosition.objects.create(nombre="Chofer")
            self.juan.save()

        data = self.api.get("/api/sandbox/base/?periodo=2026-08").data
        self.base, self.token = data["base"], data["token"]

    def test_ajustes_por_grupo_puesto_y_categoria(self):
        self.con_grupo_y_puesto()
        self.assertEqual(self.base["criterios"], {"grupo": ["Taller"], "puesto": ["Chofer"], "categoria": ["Servicios"]})

        respuesta = self.simular({"ajustes": [
            {"alcance": "grupo", "criterio": "Taller", "tipo": "porcentaje", "sentido": "aumento", "valor": "10"},
            {"alcance": "categoria", "criterio": "Servicios", "tipo": "porcentaje", "sentido": "disminucion", "valor": "50"},
        ], "hipoteticos": []})
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        ars = respuesta.data["indicadores"]["ARS"]
        self.assertEqual(ars["sueldos"]["simulado"], "1600.00")  # solo Juan: 1000 -> 1100; Ana sigue en 500
        self.assertEqual(ars["gastos"]["simulado"], "100.00")
        juan = next(e for e in respuesta.data["elementos"] if e["clave"] == f"sueldo:{self.s_juan.id}")
        self.assertEqual(juan["ajuste"]["descripcion"], "+10 % sobre los sueldos del grupo «Taller»")

        # El puesto se superpone con el grupo sobre Juan: se informa como duplicado.
        superpuesto = self.simular({"ajustes": [
            {"alcance": "grupo", "criterio": "Taller", "tipo": "porcentaje", "sentido": "aumento", "valor": "10"},
            {"alcance": "puesto", "criterio": "Chofer", "tipo": "porcentaje", "sentido": "aumento", "valor": "5"},
        ], "hipoteticos": []})
        self.assertEqual(superpuesto.status_code, 422)
        self.assertIn("ya tiene el ajuste 1", str(superpuesto.data["errores"]))

    def test_horizonte_con_tramos_baja_alta_e_inflacion(self):
        juan, ana = f"sueldo:{self.s_juan.id}", f"sueldo:{self.s_ana.id}"
        respuesta = self.simular({
            "horizonte": 3,
            "inflacion_gastos": "10",
            "ajustes": [
                {"alcance": "elementos", "elementos": [juan], "tipo": "porcentaje", "sentido": "aumento", "valor": "10", "desde": 1},
                {"alcance": "elementos", "elementos": [juan], "tipo": "porcentaje", "sentido": "aumento", "valor": "10", "desde": 3},
            ],
            "bajas": [{"clave": ana, "desde": 2}],
            "hipoteticos": [{"nombre": "Operario", "importe": "300", "moneda": "ARS", "desde": 3}],
        })
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        datos = respuesta.data
        meses = [m["indicadores"]["ARS"] for m in datos["meses"]]
        self.assertEqual([m["periodo"] for m in datos["meses"]], ["2026-08", "2026-09", "2026-10"])

        # Juan: 1100, 1100, 1210 (el segundo tramo se aplica sobre el vigente). Ana: 500, 0, 0. Alta: 0, 0, 300.
        self.assertEqual([m["sueldos"]["simulado"] for m in meses], ["1600.00", "1100.00", "1510.00"])
        # Gasto 200 con 10 % mensual acumulativo desde el mes 2.
        self.assertEqual([m["gastos"]["simulado"] for m in meses], ["200.00", "220.00", "242.00"])
        # Acumulado contra repetir la base 3 meses (1700 × 3 = 5100).
        total = datos["indicadores"]["ARS"]["total"]
        self.assertEqual((total["base"], total["simulado"]), ("5100.00", "4872.00"))

        juan_r = next(e for e in datos["elementos"] if e["clave"] == juan)
        self.assertEqual(juan_r["efectos"], {"ajustes": "410.00", "baja": "0.00", "inflacion": "0.00"})
        ana_r = next(e for e in datos["elementos"] if e["clave"] == ana)
        self.assertEqual((ana_r["baja"], ana_r["efectos"]["baja"]), (2, "-1000.00"))

    def test_tramo_posterior_a_la_baja_no_se_atribuye(self):
        juan = f"sueldo:{self.s_juan.id}"
        respuesta = self.simular({
            "horizonte": 4,
            "ajustes": [
                {"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": "10", "desde": 1},
                {"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": "10", "desde": 3},
            ],
            "bajas": [{"clave": juan, "desde": 3}],
            "hipoteticos": [],
        })
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        juan_r = next(e for e in respuesta.data["elementos"] if e["clave"] == juan)
        # Cobra 1100 los meses 1 y 2: +200 por ajustes; la baja quita 1000 × 2 meses de base.
        self.assertEqual(juan_r["efectos"], {"ajustes": "200.00", "baja": "-2000.00", "inflacion": "0.00"})
        self.assertEqual(juan_r["ajuste"]["indices"], [0])
        self.assertEqual(juan_r["simulado"], "2200.00")

    def test_validacion_de_horizonte_y_bajas(self):
        juan, gasto = f"sueldo:{self.s_juan.id}", f"gasto:{self.gasto.id}"
        respuesta = self.simular({
            "horizonte": 2,
            "inflacion_gastos": "abc",
            "ajustes": [
                {"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": "5", "desde": 2},
                {"alcance": "elementos", "elementos": [juan], "tipo": "porcentaje", "sentido": "aumento", "valor": "5", "desde": 2},
                {"alcance": "gastos", "tipo": "porcentaje", "sentido": "aumento", "valor": "5", "desde": 7},
            ],
            "bajas": [{"clave": gasto}, {"clave": juan}, {"clave": juan}],
            "hipoteticos": [],
        })
        self.assertEqual(respuesta.status_code, 422)
        mensajes = " ".join(e["mensaje"] for e in respuesta.data["errores"])
        self.assertIn("debe ser numérica", mensajes)
        self.assertIn("desde el mismo mes", mensajes)
        self.assertIn("entre 1 y 2", mensajes)
        self.assertIn("Solo se puede dar de baja un sueldo", mensajes)
        self.assertIn("ya tiene una baja simulada", mensajes)
        self.assertEqual(self.simular({"horizonte": 13, "inflacion_gastos": "1"}).status_code, 422)

    def test_comparacion_exige_el_mismo_horizonte(self):
        config = {"ajustes": [{"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": "5"}], "hipoteticos": []}
        resultados = self.simular({**config, "horizonte": 2}).data
        guardado = self.api.post("/api/sandbox/escenarios/", {
            "token": self.token, "nombre": "Dos meses", "configuracion": {**config, "horizonte": 2},
            "configuracion_huella": resultados["configuracion_huella"],
        }, format="json")
        self.assertEqual(guardado.status_code, 201, guardado.data)

        respuesta = self.api.post("/api/sandbox/comparar/", {
            "token": self.token, "configuracion": config, "escenarios": [guardado.data["id"]],
        }, format="json")
        self.assertEqual(respuesta.status_code, 409)
        self.assertIn("Proyecta 2 mes(es)", str(respuesta.data))

    def test_criterio_faltante_o_inexistente(self):
        self.con_grupo_y_puesto()
        respuesta = self.simular({"ajustes": [
            {"alcance": "grupo", "tipo": "porcentaje", "sentido": "aumento", "valor": "10"},
            {"alcance": "puesto", "criterio": "Gerente", "tipo": "porcentaje", "sentido": "aumento", "valor": "10"},
        ], "hipoteticos": []})
        self.assertEqual(respuesta.status_code, 422)
        mensajes = " ".join(e["mensaje"] for e in respuesta.data["errores"])
        self.assertIn("Elegí el grupo", mensajes)
        self.assertIn("«Gerente» no figura como puesto", mensajes)

    def test_base_es_copia_con_totales(self):
        self.assertEqual(len(self.base["elementos"]), 3)
        self.assertEqual(self.base["totales"]["ARS"], {"sueldos": "1500.00", "gastos": "200.00", "total": "1700.00"})
        self.assertEqual(self.api.get("/api/sandbox/base/?periodo=2020-01").status_code, 404)  # 2a

    def test_simula_sin_tocar_registros_reales(self):
        respuesta = self.simular({
            "ajustes": [
                {"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": "10"},
                {"alcance": "elementos", "elementos": [f"gasto:{self.gasto.id}"], "tipo": "fijo", "sentido": "disminucion", "valor": "50", "moneda": "ARS"},
            ],
            "hipoteticos": [{"nombre": "Operario", "importe": "800", "moneda": "ARS"}],
            "supuestos": "Prueba",
        })
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        ars = respuesta.data["indicadores"]["ARS"]

        self.assertEqual(ars["sueldos"]["simulado"], "2450.00")  # 1100 + 550 + 800
        self.assertEqual(ars["gastos"]["simulado"], "150.00")
        self.assertEqual(ars["total"]["diferencia"], "900.00")
        self.assertEqual(ars["total"]["porcentaje"], "52.94")

        with tenant_context(self.tenant_a.id):
            self.assertEqual(Salary.objects.get(id=self.s_juan.id).sueldo_total, Decimal("1000"))
            self.assertEqual(Expense.objects.get(id=self.gasto.id).amount, Decimal("200"))

    def test_validacion_detalla_errores(self):
        clave = f"sueldo:{self.s_juan.id}"
        respuesta = self.simular({
            "ajustes": [
                {"alcance": "elementos", "elementos": [clave], "tipo": "fijo", "sentido": "disminucion", "valor": "5000"},
                {"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": "abc"},
                {"alcance": "elementos", "elementos": ["sueldo:99999"], "tipo": "porcentaje", "sentido": "aumento", "valor": "1"},
            ],
            "hipoteticos": [{"nombre": "", "importe": "0", "moneda": "EUR"}],
        })
        self.assertEqual(respuesta.status_code, 422)
        mensajes = " ".join(e["mensaje"] for e in respuesta.data["errores"])
        self.assertIn("importe negativo", mensajes)
        self.assertIn("valor numérico", mensajes)
        self.assertIn("ya tiene el ajuste", mensajes)  # duplicado sobre Juan
        self.assertIn("no pertenece a la situación de base", mensajes)
        self.assertIn("mayor que cero", mensajes)
        self.assertIn("moneda", mensajes)

    def test_porcentaje_no_calculable_con_base_cero(self):
        respuesta = self.simular({"ajustes": [], "hipoteticos": [{"nombre": "Dev", "importe": "100", "moneda": "USD"}]})
        usd = respuesta.data["indicadores"]["USD"]["sueldos"]
        self.assertEqual(usd["diferencia"], "100.00")
        self.assertIsNone(usd["porcentaje"])

    def test_base_alterada_se_rechaza(self):
        respuesta = self.api.post("/api/sandbox/simular/", {"token": self.token + "x", "configuracion": {}}, format="json")
        self.assertEqual(respuesta.status_code, 409)

    def test_guardar_actualizar_y_comparar(self):
        conf_a = {"ajustes": [{"alcance": "todo", "tipo": "porcentaje", "sentido": "aumento", "valor": "10"}], "hipoteticos": [], "supuestos": ""}
        conf_b = {"ajustes": [{"alcance": "todo", "tipo": "porcentaje", "sentido": "aumento", "valor": "20"}], "hipoteticos": [], "supuestos": ""}
        res_a = self.simular(conf_a).data

        desactualizado = self.api.post("/api/sandbox/escenarios/", {
            "nombre": "A", "token": self.token, "configuracion": conf_b, "configuracion_huella": res_a["configuracion_huella"],
        }, format="json")
        self.assertEqual(desactualizado.status_code, 409)  # 4b
        self.assertEqual(self.api.post("/api/sandbox/escenarios/", {"nombre": " ", "token": self.token}, format="json").status_code, 400)

        guardado = self.api.post("/api/sandbox/escenarios/", {
            "nombre": "Suba 10", "token": self.token, "configuracion": conf_a, "configuracion_huella": res_a["configuracion_huella"],
        }, format="json")
        self.assertEqual(guardado.status_code, 201, guardado.data)

        res_b = self.simular(conf_b).data
        actualizado = self.api.put(f"/api/sandbox/escenarios/{guardado.data['id']}/", {
            "nombre": "Suba 20", "token": self.token, "configuracion": conf_b, "configuracion_huella": res_b["configuracion_huella"],
        }, format="json")
        self.assertEqual(actualizado.data["id"], guardado.data["id"])
        self.assertEqual(Scenario.objects.count(), 1)

        comparacion = self.api.post("/api/sandbox/comparar/", {
            "token": self.token, "configuracion": conf_a, "escenarios": [guardado.data["id"]],
        }, format="json")
        total = comparacion.data["escenarios"][0]["indicadores"]["ARS"]["total"]
        self.assertEqual(total["base"], "1870.00")  # escenario actual (+10 %) como referencia
        self.assertEqual(total["simulado"], "2040.00")
        self.assertEqual(total["porcentaje"], "9.09")

    def test_escenarios_de_otra_empresa_no_se_ven(self):
        with tenant_context(self.tenant_b.id):
            Scenario.objects.create(nombre="Ajeno", periodo=AGO, base={}, configuracion={}, resultados={}, reglas_version="1.0")
        self.assertEqual(self.api.get("/api/sandbox/escenarios/").data["escenarios"], [])

    def test_requiere_seccion_sandbox(self):
        user = User.objects.create_user("lector", password="x")
        TenantMembership.objects.create(user=user, tenant=self.tenant_a, secciones=["sueldos"])
        self.assertEqual(self.client_for(user, self.tenant_a).get("/api/sandbox/base/?periodo=2026-08").status_code, 403)


class SandboxIaTests(SandboxApiTests):

    def proponer(self, asistente, instruccion="Subí 10% los sueldos"):
        with mock.patch("Sandbox.ia.obtener_asistente", return_value=asistente):
            return self.api.post("/api/sandbox/ia/proponer/", {
                "token": self.token, "configuracion": {}, "instruccion": instruccion,
            }, format="json")

    def explicar(self, asistente, configuracion):
        with mock.patch("Sandbox.ia.obtener_asistente", return_value=asistente):
            return self.api.post("/api/sandbox/ia/explicar/", {"token": self.token, "configuracion": configuracion}, format="json")

    def test_propuesta_valida_no_se_incorpora_sola(self):
        asistente = AsistenteFalso(propuesta={
            "aclaracion": None,
            "ajustes": [{"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": 10}],
            "hipoteticos": [{"nombre": "Operario", "importe": 900000, "moneda": "ARS"}],
            "supuestos": "Suba general", "no_admitidas": ["Despidos con indemnización"],
        })
        respuesta = self.proponer(asistente)

        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertEqual(respuesta.data["ajustes"][0]["valor"], "10")
        self.assertEqual(respuesta.data["ajustes"][0]["modo"], "agrega")
        self.assertEqual(respuesta.data["hipoteticos"][0]["importe"], "900000")
        self.assertEqual(respuesta.data["no_admitidas"], ["Despidos con indemnización"])
        self.assertEqual(Scenario.objects.count(), 0)
        self.assertEqual(len(asistente.contextos[0]["elementos"]), 3)

    def test_propuesta_ambigua_pide_aclaracion(self):
        respuesta = self.proponer(AsistenteFalso(propuesta={
            "aclaracion": "¿Cuánto querés aumentar?", "ajustes": [], "hipoteticos": [], "supuestos": "", "no_admitidas": [],
        }))
        self.assertEqual(respuesta.data["aclaracion"], "¿Cuánto querés aumentar?")

    def test_propuesta_con_elementos_inexistentes_no_es_utilizable(self):
        respuesta = self.proponer(AsistenteFalso(propuesta={
            "ajustes": [{"alcance": "elementos", "elementos": ["sueldo:424242"], "tipo": "porcentaje", "sentido": "aumento", "valor": 5}],
            "hipoteticos": [], "supuestos": "", "no_admitidas": [],
        }))
        self.assertEqual(respuesta.status_code, 422)

    def test_ia_demorada_devuelve_504_sin_marcarla_como_no_disponible(self):
        respuesta = self.proponer(AsistenteFalso(demora=True))
        self.assertEqual(respuesta.status_code, 504)
        self.assertTrue(respuesta.data["ia_disponible"])

    def test_el_contexto_de_la_propuesta_no_lleva_importes(self):
        asistente = AsistenteFalso(propuesta={"aclaracion": "¿Cuánto?", "ajustes": [], "hipoteticos": [], "supuestos": "", "no_admitidas": []})
        self.proponer(asistente)
        elementos = asistente.contextos[0]["elementos"]
        self.assertTrue(elementos)
        self.assertTrue(all("importe" not in e and "moneda" not in e for e in elementos))
        self.assertTrue(all(e["clave"] and e["descripcion"] for e in elementos))

    def test_ia_caida_devuelve_503_y_lo_manual_sigue(self):
        self.assertEqual(self.proponer(AsistenteFalso(falla=True)).status_code, 503)
        self.assertEqual(self.simular({"ajustes": [{"alcance": "todo", "tipo": "porcentaje", "sentido": "aumento", "valor": "1"}]}).status_code, 200)

    def test_explicacion_usa_hechos_y_rechaza_cifras_inventadas(self):
        conf = {"ajustes": [{"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": "10"}], "hipoteticos": []}

        buena = AsistenteFalso(explicacion="Los sueldos suben 10 % y el total crece un +8,82 %.")
        respuesta = self.explicar(buena, conf)
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        # La IA recibe hechos sin importes; las cifras las devuelve el sistema aparte.
        self.assertFalse(any("$" in h for h in buena.contextos[0]["hechos"]))
        self.assertTrue(any("$ 1.650,00" in c for c in respuesta.data["cifras"]))

        # Un importe escrito por la IA se rechaza aunque exista en los resultados (podría atribuirlo mal).
        con_importe = AsistenteFalso(explicacion="Los sueldos pasan a $ 1.650,00.")
        self.assertEqual(self.explicar(con_importe, conf).status_code, 422)

        inventada = AsistenteFalso(explicacion="El total pasa a $ 9.999.999,00, un 37 % más.")
        self.assertEqual(self.explicar(inventada, conf).status_code, 422)
        self.assertEqual(self.explicar(AsistenteFalso(explicacion=""), conf).status_code, 422)

        # Un porcentaje parecido pero distinto del calculado (8,80 por 8,82) también se rechaza.
        casi = AsistenteFalso(explicacion="El total sube un 8,80 %.")
        self.assertEqual(self.explicar(casi, conf).status_code, 422)
        redondeado = AsistenteFalso(explicacion="El total sube cerca de un 8,8 %.")
        self.assertEqual(self.explicar(redondeado, conf).status_code, 200)

    def test_propuesta_por_nombre_y_sin_superposiciones(self):
        respuesta = self.proponer(AsistenteFalso(propuesta={
            "ajustes": [
                {"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": 8},
                {"alcance": "elementos", "elementos": ["perez"], "tipo": "porcentaje", "sentido": "aumento", "valor": 8},
            ],
            "hipoteticos": [], "supuestos": "", "no_admitidas": [],
        }), "Subí 8% a Pérez")
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertEqual(len(respuesta.data["ajustes"]), 1)
        self.assertEqual(respuesta.data["ajustes"][0]["elementos"], [f"sueldo:{self.s_ana.id}"])

    def test_propuesta_por_grupo_resuelve_el_nombre(self):
        self.con_grupo_y_puesto()
        asistente = AsistenteFalso(propuesta={
            "ajustes": [{"alcance": "grupo", "criterio": "taller", "tipo": "porcentaje", "sentido": "aumento", "valor": 10}],
            "hipoteticos": [], "supuestos": "", "no_admitidas": [],
        })
        respuesta = self.proponer(asistente, "Subí 10% al grupo taller")
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertEqual(respuesta.data["ajustes"][0]["criterio"], "Taller")
        self.assertEqual(asistente.contextos[0]["grupos"], ["Taller"])

    def test_propuesta_con_tramos_y_baja_por_apellido(self):
        asistente = AsistenteFalso(propuesta={
            "ajustes": [
                {"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": 5, "desde": "2026-08"},
                {"alcance": "sueldos", "tipo": "porcentaje", "sentido": "aumento", "valor": 4, "desde": "noviembre"},
            ],
            "bajas": [{"empleado": "Pérez", "desde": "2026-10"}],
            "hipoteticos": [], "horizonte": None, "inflacion_gastos": 2, "supuestos": "", "no_admitidas": [],
        })
        respuesta = self.proponer(asistente, "5% ahora, 4% en el mes 4, Pérez se va en el mes 3 y gastos 2% mensual")
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        datos = respuesta.data
        self.assertEqual(datos["bajas"], [{"clave": f"sueldo:{self.s_ana.id}", "desde": 3, "origen": "ia"}])
        self.assertEqual(datos["horizonte"], 4)  # no lo pidió: se extiende hasta el último tramo
        self.assertEqual(datos["inflacion_gastos"], "2")
        self.assertEqual([a["desde"] for a in datos["ajustes"]], [1, 4])
        self.assertIn("2026-08 = agosto 2026", asistente.contextos[0]["calendario"])
