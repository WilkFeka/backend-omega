"""
CU-004 Omega Sandbox: endpoints.

    GET  /api/sandbox/base/?periodo=AAAA-MM      situación de base (CU-004-001)
    POST /api/sandbox/simular/                   validar + calcular + comparar (003-005)
    POST /api/sandbox/ia/proponer/               propuesta de cambios con IA (002-002)
    POST /api/sandbox/ia/explicar/               explicación de resultados con IA (006)
    POST /api/sandbox/comparar/                  comparar con escenarios guardados (005-001)
    GET/POST /api/sandbox/escenarios/            listar / guardar (007)
    GET/PUT/DELETE /api/sandbox/escenarios/<id>/ recuperar / actualizar / eliminar
    GET  /api/sandbox/ia/estado/                 ¿está disponible la asistencia?

Ningún endpoint escribe en sueldos ni gastos: solo leen la base y guardan escenarios.
"""

import threading

from django.conf import settings
from django.db import transaction
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from Users.permissions import requiere_seccion

from . import ia
from .escenario import (
    EscenarioError,
    calcular,
    comparar_con_otros,
    firmar_base,
    huella,
    leer_base,
    normalizar_configuracion,
    obtener_base,
    parse_periodo,
)
from .models import Scenario
from .services import AsistenteDemorado, AsistenteNoDisponible, ExplicarResultadosIA, ProponerCambiosIA


def error(mensaje, codigo=status.HTTP_400_BAD_REQUEST, **extra):
    return Response({"detail": mensaje, **extra}, status=codigo)


def escenario_resumen(item):
    return {
        "id": item.id,
        "nombre": item.nombre,
        "descripcion": item.descripcion,
        "periodo": item.periodo.strftime("%Y-%m"),
        "reglas_version": item.reglas_version,
        "indicadores": item.resultados.get("indicadores", {}),
        "ajustes": len(item.configuracion.get("ajustes", [])),
        "hipoteticos": len(item.configuracion.get("hipoteticos", [])),
        "bajas": len(item.configuracion.get("bajas", [])),
        "horizonte": item.configuracion.get("horizonte", 1),
        "creado_por": item.creado_por.get_full_name() or item.creado_por.username if item.creado_por else None,
        "updated_at": item.updated_at,
    }


def escenario_detalle(item):
    return {
        **escenario_resumen(item),
        "base": item.base,
        "token": firmar_base(item.base),
        "configuracion": item.configuracion,
        "resultados": item.resultados,
        "explicacion": item.explicacion,
    }


class SandboxView(APIView):
    permission_classes = [requiere_seccion("sandbox")]

    def handle_exception(self, exc):
        if isinstance(exc, EscenarioError):
            return error(exc.mensaje, exc.codigo)
        if isinstance(exc, AsistenteDemorado):
            # La IA existe pero no respondió a tiempo: no se la marca como no disponible.
            return error(str(exc), status.HTTP_504_GATEWAY_TIMEOUT, ia_disponible=True)
        if isinstance(exc, AsistenteNoDisponible):
            return error(str(exc), status.HTTP_503_SERVICE_UNAVAILABLE, ia_disponible=False)
        return super().handle_exception(exc)

    def escenario_en_preparacion(self, request):
        base = leer_base(request.data.get("token"))
        configuracion = normalizar_configuracion(request.data.get("configuracion"))
        return base, configuracion

    def calcular_o_error(self, base, configuracion):
        resultados, validacion = calcular(base, configuracion)

        if not validacion.valida:
            raise EscenarioInvalido(validacion.errores)

        return resultados


class EscenarioInvalido(EscenarioError):
    def __init__(self, errores):
        super().__init__("El escenario tiene datos para corregir.", 422)
        self.errores = errores


class SandboxBaseAPIView(SandboxView):
    """CU-004-001: copia independiente de sueldos y gastos del período."""

    def get(self, request):
        base = obtener_base(parse_periodo(request.query_params.get("periodo")))
        return Response({"base": base, "token": firmar_base(base)})


class SandboxSimulateAPIView(SandboxView):
    """CU-004-003 → 004 → 005: valida, calcula y compara sin tocar registros reales."""

    def post(self, request):
        base, configuracion = self.escenario_en_preparacion(request)

        try:
            resultados = self.calcular_o_error(base, configuracion)
        except EscenarioInvalido as exc:
            return error(exc.mensaje, exc.codigo, errores=exc.errores)

        return Response(resultados)


class SandboxProposeAPIView(SandboxView):
    """CU-004-002-002: la IA interpreta el pedido; el usuario confirma después."""

    def post(self, request):
        base, configuracion = self.escenario_en_preparacion(request)
        propuesta = ProponerCambiosIA(ia.obtener_asistente()).ejecutar(request.data.get("instruccion"), base, configuracion)
        return Response(propuesta)


class SandboxExplainAPIView(SandboxView):
    """CU-004-006: los números los calcula el sistema; la IA solo redacta."""

    def post(self, request):
        base, configuracion = self.escenario_en_preparacion(request)

        try:
            resultados = self.calcular_o_error(base, configuracion)
        except EscenarioInvalido:
            return error("Los resultados están desactualizados: volvé a simular antes de pedir la explicación.", 409)

        comparacion = None
        ids = request.data.get("comparar_con") or []

        if ids:
            otros = [(item, item.resultados) for item in Scenario.objects.filter(id__in=ids)]
            comparacion, _ = comparar_con_otros(resultados, otros)

        explicacion = ExplicarResultadosIA(ia.obtener_asistente()).ejecutar(base, configuracion, resultados, comparacion)
        return Response(explicacion)


class SandboxCompareAPIView(SandboxView):
    """CU-004-005-001: el escenario actual es la referencia."""

    def post(self, request):
        base, configuracion = self.escenario_en_preparacion(request)
        ids = request.data.get("escenarios") or []

        if not isinstance(ids, list) or not ids:
            return error("Seleccioná al menos un escenario para comparar.")

        try:
            actual = self.calcular_o_error(base, configuracion)
        except EscenarioInvalido:
            return error("Los resultados actuales están desactualizados: volvé a simular.", 409)

        excluir = request.data.get("excluir_id")
        otros = [(item, item.resultados) for item in Scenario.objects.filter(id__in=ids).exclude(id=excluir)]
        comparados, descartados = comparar_con_otros(actual, otros)

        if not comparados:
            return error("Ninguno de los escenarios seleccionados es compatible.", 409, descartados=descartados)

        return Response({"actual": actual["indicadores"], "escenarios": comparados, "descartados": descartados})


class SandboxScenarioListAPIView(SandboxView):

    def get(self, request):
        items = Scenario.objects.select_related("creado_por")
        periodo = request.query_params.get("periodo")

        if periodo:
            items = items.filter(periodo=parse_periodo(periodo))

        return Response({"escenarios": [escenario_resumen(item) for item in items]})

    def post(self, request):
        """CU-004-007: guarda como escenario nuevo."""
        item = Guardar(request).ejecutar(Scenario(creado_por=request.user))
        return Response(escenario_detalle(item), status=status.HTTP_201_CREATED)


class SandboxScenarioDetailAPIView(SandboxView):

    def get_item(self, scenario_id):
        item = Scenario.objects.select_related("creado_por").filter(id=scenario_id).first()

        if not item:
            raise EscenarioError("El escenario no existe.", 404)

        return item

    def get(self, request, scenario_id):
        return Response(escenario_detalle(self.get_item(scenario_id)))

    def put(self, request, scenario_id):
        """Flujo 3a de CU-004-007: actualizar conservando el identificador."""
        item = Guardar(request).ejecutar(self.get_item(scenario_id))
        return Response(escenario_detalle(item))

    def delete(self, request, scenario_id):
        self.get_item(scenario_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class Guardar:

    def __init__(self, request):
        self.request = request

    def ejecutar(self, item):
        datos = self.request.data
        nombre = str(datos.get("nombre") or "").strip()

        if not nombre:
            raise EscenarioError("Ingresá un nombre para el escenario.")

        base = leer_base(datos.get("token"))
        configuracion = normalizar_configuracion(datos.get("configuracion"))

        # 4b: los resultados deben corresponder a la configuración actual.
        if datos.get("configuracion_huella") != huella(configuracion):
            raise EscenarioError("Los resultados están desactualizados: volvé a simular antes de guardar.", 409)

        resultados, validacion = calcular(base, configuracion)

        if not validacion.valida:
            raise EscenarioError("El escenario tiene datos para corregir antes de guardarlo.", 422)

        explicacion = datos.get("explicacion")
        if not isinstance(explicacion, dict) or explicacion.get("configuracion_huella") != resultados["configuracion_huella"]:
            explicacion = None

        item.nombre = nombre[:120]
        item.descripcion = str(datos.get("descripcion") or "").strip()[:2000]
        item.periodo = parse_periodo(base["periodo"])
        item.base = base
        item.configuracion = configuracion
        item.resultados = resultados
        item.reglas_version = resultados["reglas"]["version"]
        item.explicacion = explicacion

        with transaction.atomic():
            item.save()

        return item


class SandboxAiStatusAPIView(SandboxView):

    def get(self, request):
        try:
            modelos = ia.OllamaAdapter().cliente.list()
            nombres = [m.model for m in modelos.models]
            disponible = any(n == settings.OLLAMA_MODEL or n.startswith(settings.OLLAMA_MODEL + ":") for n in nombres)
            if disponible:
                # Al abrir el Sandbox se carga el modelo en segundo plano, mientras el usuario arma el escenario.
                threading.Thread(target=ia.OllamaAdapter().precalentar, daemon=True).start()
            return Response({"disponible": disponible, "modelo": settings.OLLAMA_MODEL})
        except Exception:
            return Response({"disponible": False, "modelo": settings.OLLAMA_MODEL})
