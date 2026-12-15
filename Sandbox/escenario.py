"""
CU-004 Simular un escenario empresarial: base, validación, cálculo y comparación.

Todo trabaja sobre copias en memoria (diccionarios). Nada de este módulo
escribe en Salary ni en Expense: los registros reales no se modifican.
"""

import hashlib
import json

from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.core import signing
from django.utils import timezone

from Expenses.models import Expense
from Salaries.models import Salary

REGLAS_VERSION = "2.0"
REGLAS_DESCRIPCION = [
    "La proyección repite la situación de base en cada mes del horizonte; el mes 1 es el período de base.",
    "Cada ajuste rige desde el mes indicado. Si un elemento tiene varios tramos, cada uno se aplica sobre el importe vigente en ese mes.",
    "Los importes fijos se suman o restan a cada elemento afectado, en su misma moneda.",
    "La variación mensual de gastos se acumula mes a mes desde el mes 2, después de los ajustes.",
    "Una baja deja el sueldo en cero desde el mes indicado. No incluye indemnizaciones ni otros conceptos.",
    "Los empleados hipotéticos se suman desde su mes de alta con su importe propio, sin aplicarles los ajustes.",
    "Los indicadores son el acumulado del horizonte. Cada importe se redondea a 2 decimales y nunca se mezclan monedas.",
]
HORIZONTE_MAXIMO = 12

MONEDAS = ("ARS", "USD")
# "grupo" y "puesto" filtran sueldos; "categoria" filtra gastos. Los tres usan ajuste["criterio"].
CRITERIOS = {"grupo": "sueldo", "puesto": "sueldo", "categoria": "gasto"}
ALCANCES = ("elementos", "sueldos", "gastos", "todo", *CRITERIOS)
TIPOS = ("porcentaje", "fijo")
SENTIDOS = ("aumento", "disminucion")
CENTAVO = Decimal("0.01")
FIRMA_SAL = "sandbox.base"


def redondear(valor):
    return Decimal(valor).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def huella(datos):
    texto = json.dumps(datos, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(texto.encode()).hexdigest()[:16]


class EscenarioError(Exception):
    def __init__(self, mensaje, codigo=400):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.codigo = codigo


# =========================================================
# CU-004-001 Definir situación de base
# =========================================================

def obtener_base(periodo):
    """Copia independiente de las liquidaciones no anuladas y los gastos del período."""
    sueldos = (
        Salary.objects.filter(periodo=periodo, anulado=False)
        .select_related("employee__group", "employee__position")
        .prefetch_related("discounts", "additionals")
    )
    gastos = Expense.objects.filter(period=periodo, amount__isnull=False).select_related("employee")

    elementos = []

    for item in sueldos:
        (moneda, importe), = item.importePorMoneda().items()
        elementos.append({
            "clave": f"sueldo:{item.id}",
            "tipo": "sueldo",
            "descripcion": f"{item.employee.apellido}, {item.employee.nombre}",
            "detalle": "Importe final de la liquidación",
            "moneda": moneda,
            "importe": str(redondear(importe)),
            "grupo": getattr(item.employee.group, "nombre", None),
            "puesto": getattr(item.employee.position, "nombre", None),
        })

    for item in gastos:
        (moneda, importe), = item.importePorMoneda().items()
        elementos.append({
            "clave": f"gasto:{item.id}",
            "tipo": "gasto",
            "descripcion": item.description,
            "detalle": item.get_category_display(),
            "moneda": moneda,
            "importe": str(redondear(importe)),
            "categoria": item.get_category_display(),
        })

    if not elementos:
        raise EscenarioError("No hay liquidaciones ni gastos en el período seleccionado. Elegí otro período.", 404)

    elementos.sort(key=lambda item: (item["tipo"] != "sueldo", item["descripcion"].lower()))

    return {
        "periodo": periodo.strftime("%Y-%m"),
        "obtenida_at": timezone.now().isoformat(timespec="seconds"),
        "elementos": elementos,
        "criterios": criterios_de(elementos),
        "totales": totales_de([(e["tipo"], e["moneda"], Decimal(e["importe"])) for e in elementos]),
    }


def criterios_de(elementos):
    """Grupos, puestos y categorías presentes en la base: lo que se puede elegir como alcance."""
    return {
        criterio: sorted({e[criterio] for e in elementos if e.get(criterio)}, key=str.lower)
        for criterio in CRITERIOS
    }


def firmar_base(base):
    """La base viaja al navegador firmada: el servidor detecta cualquier alteración."""
    return signing.dumps(base, salt=FIRMA_SAL, compress=True)


def leer_base(token):
    try:
        return signing.loads(token, salt=FIRMA_SAL)
    except (signing.BadSignature, TypeError):
        raise EscenarioError("No se pudo recuperar la situación de base. Volvé a obtenerla.", 409)


def totales_de(filas):
    """filas: (tipo, moneda, importe). Devuelve {moneda: {sueldos, gastos, total}}."""
    totales = {}

    for tipo, moneda, importe in filas:
        actual = totales.setdefault(moneda, {"sueldos": Decimal(0), "gastos": Decimal(0), "total": Decimal(0)})
        actual["sueldos" if tipo == "sueldo" else "gastos"] += importe
        actual["total"] += importe

    return {moneda: {k: str(redondear(v)) for k, v in valores.items()} for moneda, valores in sorted(totales.items())}


# =========================================================
# CU-004-002 Configuración (normalización)
# =========================================================

def configuracion_vacia():
    return {"ajustes": [], "hipoteticos": [], "bajas": [], "supuestos": "", "horizonte": 1, "inflacion_gastos": ""}


def leer_entero(valor, defecto=None):
    try:
        numero = Decimal(str(valor).strip())
    except (InvalidOperation, TypeError):
        return defecto
    return int(numero) if numero.is_finite() and numero == int(numero) else defecto


def normalizar_configuracion(datos):
    datos = datos if isinstance(datos, dict) else {}
    vacio = datos.get("horizonte") in (None, "")
    return {
        "ajustes": [dict(item) for item in datos.get("ajustes") or [] if isinstance(item, dict)],
        "hipoteticos": [dict(item) for item in datos.get("hipoteticos") or [] if isinstance(item, dict)],
        "bajas": [dict(item) for item in datos.get("bajas") or [] if isinstance(item, dict)],
        "supuestos": str(datos.get("supuestos") or "").strip()[:2000],
        # Un valor no entero se conserva tal cual para que la validación lo informe.
        "horizonte": 1 if vacio else leer_entero(datos.get("horizonte"), datos.get("horizonte")),
        "inflacion_gastos": str(datos.get("inflacion_gastos") or "").strip(),
    }


def desde_de(item):
    """Mes desde el que rige un ajuste, baja o alta. Por defecto, el mes 1."""
    return 1 if item.get("desde") in (None, "") else leer_entero(item.get("desde"))


def periodo_del_mes(periodo, mes):
    """'2026-08', 3 -> '2026-10'."""
    anio, numero = (int(x) for x in periodo.split("-"))
    total = anio * 12 + numero - 1 + mes - 1
    return f"{total // 12}-{total % 12 + 1:02d}"


def leer_decimal(valor):
    if valor is None or isinstance(valor, bool) or str(valor).strip() == "":
        return None

    try:
        numero = Decimal(str(valor).strip().replace(",", "."))
    except InvalidOperation:
        return None

    return numero if numero.is_finite() else None


def afectados(ajuste, base):
    """Resuelve el alcance de un ajuste a las claves de elementos de la base."""
    alcance = ajuste.get("alcance")
    elementos = base["elementos"]

    if alcance == "sueldos":
        return [e["clave"] for e in elementos if e["tipo"] == "sueldo"]
    if alcance == "gastos":
        return [e["clave"] for e in elementos if e["tipo"] == "gasto"]
    if alcance == "todo":
        return [e["clave"] for e in elementos]
    if alcance in CRITERIOS:
        criterio = ajuste.get("criterio")
        return [e["clave"] for e in elementos if criterio and e["tipo"] == CRITERIOS[alcance] and e.get(alcance) == criterio]

    return list(dict.fromkeys(str(clave) for clave in ajuste.get("elementos") or []))


def describir_ajuste(ajuste):
    valor = ajuste.get("valor")
    signo = "+" if ajuste.get("sentido") == "aumento" else "−"
    alcance = {
        "sueldos": "todos los sueldos",
        "gastos": "todos los gastos",
        "todo": "sueldos y gastos",
        "grupo": f"los sueldos del grupo «{ajuste.get('criterio')}»",
        "puesto": f"los sueldos del puesto «{ajuste.get('criterio')}»",
        "categoria": f"los gastos de «{ajuste.get('criterio')}»",
    }.get(ajuste.get("alcance"), f"{len(ajuste.get('elementos') or [])} elemento(s)")

    desde = desde_de(ajuste)
    tramo = f" desde el mes {desde}" if desde and desde > 1 else ""

    if ajuste.get("tipo") == "porcentaje":
        return f"{signo}{valor} % sobre {alcance}{tramo}"

    return f"{signo}{ajuste.get('moneda') or ''} {valor} fijo sobre {alcance}{tramo}".replace("  ", " ")


# =========================================================
# CU-004-003 Validar escenario
# =========================================================

@dataclass
class Validacion:
    errores: list = field(default_factory=list)

    def agregar(self, seccion, indice, campo, mensaje):
        self.errores.append({"seccion": seccion, "indice": indice, "campo": campo, "mensaje": mensaje})

    @property
    def valida(self):
        return not self.errores


def validar(base, configuracion):
    validacion = Validacion()
    por_clave = {e["clave"]: e for e in base["elementos"]}
    usados = {}  # (clave, desde) -> índice del ajuste: dos ajustes en el mismo mes se superponen

    horizonte = configuracion.get("horizonte", 1)
    horizonte_valido = isinstance(horizonte, int) and 1 <= horizonte <= HORIZONTE_MAXIMO
    if not horizonte_valido:
        validacion.agregar("horizonte", None, "horizonte", f"El horizonte debe ser de 1 a {HORIZONTE_MAXIMO} meses.")

    def validar_desde(seccion, indice, item):
        desde = desde_de(item)
        if desde is None or desde < 1 or (horizonte_valido and desde > horizonte):
            validacion.agregar(seccion, indice, "desde", f"El mes de inicio debe estar entre 1 y {horizonte if horizonte_valido else HORIZONTE_MAXIMO}.")
            return None
        return desde

    inflacion = configuracion.get("inflacion_gastos", "")
    if inflacion != "":
        numero = leer_decimal(inflacion)
        if numero is None:
            validacion.agregar("horizonte", None, "inflacion_gastos", "La variación mensual de gastos debe ser numérica.")
        elif not Decimal(-50) <= numero <= Decimal(50):
            validacion.agregar("horizonte", None, "inflacion_gastos", "La variación mensual de gastos debe estar entre −50 % y 50 %.")

    for indice, ajuste in enumerate(configuracion["ajustes"]):
        alcance, tipo, sentido = ajuste.get("alcance"), ajuste.get("tipo"), ajuste.get("sentido")
        valor = leer_decimal(ajuste.get("valor"))

        # 2a / 4a: datos obligatorios y operaciones admitidas
        if alcance not in ALCANCES:
            validacion.agregar("ajustes", indice, "alcance", "Definí el alcance del ajuste.")
        if tipo not in TIPOS:
            validacion.agregar("ajustes", indice, "tipo", "Elegí si el ajuste es porcentual o de importe fijo.")
        if sentido not in SENTIDOS:
            validacion.agregar("ajustes", indice, "sentido", "Indicá si es un aumento o una disminución.")

        # 5a: valores numéricos
        if valor is None:
            validacion.agregar("ajustes", indice, "valor", "Ingresá un valor numérico.")
        elif valor <= 0:
            validacion.agregar("ajustes", indice, "valor", "El valor debe ser mayor que cero.")
        elif tipo == "porcentaje" and sentido == "disminucion" and valor > 100:
            validacion.agregar("ajustes", indice, "valor", "Una disminución mayor al 100 % generaría importes negativos.")

        desde = validar_desde("ajustes", indice, ajuste)
        claves = afectados(ajuste, base) if alcance in ALCANCES else []

        if alcance in CRITERIOS:
            nombre = {"grupo": "el grupo", "puesto": "el puesto", "categoria": "la categoría"}[alcance]
            disponibles = criterios_de(base["elementos"])[alcance]

            if not ajuste.get("criterio"):
                validacion.agregar("ajustes", indice, "criterio", f"Elegí {nombre} al que se aplica el ajuste.")
                continue
            if ajuste["criterio"] not in disponibles:
                validacion.agregar("ajustes", indice, "criterio", f"«{ajuste['criterio']}» no figura como {nombre[3:]} en la situación de base.")
                continue

        if alcance in ALCANCES and not claves:
            validacion.agregar("ajustes", indice, "elementos", "El ajuste no afecta a ningún elemento.")

        for clave in claves:
            elemento = por_clave.get(clave)

            # 3a: elementos ajenos a la base o moneda incompatible
            if not elemento:
                validacion.agregar("ajustes", indice, "elementos", f"El elemento «{clave}» no pertenece a la situación de base.")
                continue
            if tipo == "fijo" and ajuste.get("moneda") and ajuste["moneda"] != elemento["moneda"]:
                validacion.agregar(
                    "ajustes", indice, "moneda",
                    f"El importe fijo está en {ajuste['moneda']} y «{elemento['descripcion']}» en {elemento['moneda']}.",
                )

            # 4a: ajustes duplicados sobre un mismo elemento en el mismo mes (en meses distintos son tramos)
            if (clave, desde) in usados:
                validacion.agregar(
                    "ajustes", indice, "elementos",
                    f"«{elemento['descripcion']}» ya tiene el ajuste {usados[(clave, desde)] + 1} desde el mismo mes. "
                    "Combiná o eliminá uno de los dos, o hacelo regir desde otro mes.",
                )
            else:
                usados[(clave, desde)] = indice

            # 5a: disminuciones que generarían importes negativos
            if valor is not None and valor > 0 and sentido == "disminucion" and tipo == "fijo":
                if valor > Decimal(elemento["importe"]):
                    validacion.agregar(
                        "ajustes", indice, "valor",
                        f"Restar {valor} a «{elemento['descripcion']}» generaría un importe negativo.",
                    )

    for indice, hipotetico in enumerate(configuracion["hipoteticos"]):
        importe = leer_decimal(hipotetico.get("importe"))

        if not str(hipotetico.get("nombre") or "").strip():
            validacion.agregar("hipoteticos", indice, "nombre", "Ingresá una identificación para el empleado hipotético.")
        if hipotetico.get("moneda") not in MONEDAS:
            validacion.agregar("hipoteticos", indice, "moneda", "Elegí la moneda del importe (ARS o USD).")
        if importe is None:
            validacion.agregar("hipoteticos", indice, "importe", "Ingresá un importe salarial numérico.")
        elif importe <= 0:
            validacion.agregar("hipoteticos", indice, "importe", "El importe salarial debe ser mayor que cero.")
        validar_desde("hipoteticos", indice, hipotetico)

    dados_de_baja = set()
    for indice, baja in enumerate(configuracion.get("bajas", [])):
        elemento = por_clave.get(baja.get("clave"))
        validar_desde("bajas", indice, baja)

        if not elemento or elemento["tipo"] != "sueldo":
            validacion.agregar("bajas", indice, "clave", "Solo se puede dar de baja un sueldo de la situación de base.")
        elif elemento["clave"] in dados_de_baja:
            validacion.agregar("bajas", indice, "clave", f"«{elemento['descripcion']}» ya tiene una baja simulada.")
        else:
            dados_de_baja.add(elemento["clave"])

    if not any((configuracion["ajustes"], configuracion["hipoteticos"], configuracion.get("bajas"), inflacion)):
        validacion.agregar("ajustes", None, None, "Configurá al menos un ajuste, un alta, una baja o una variación mensual de gastos.")

    return validacion


# =========================================================
# CU-004-004 Calcular resultados simulados
# CU-004-005 Comparar con la situación de base
# =========================================================

def variacion(base, simulado):
    base, simulado = Decimal(base), Decimal(simulado)
    diferencia = redondear(simulado - base)
    porcentaje = None if base == 0 else redondear(diferencia / base * 100)
    tendencia = "aumento" if diferencia > 0 else "disminucion" if diferencia < 0 else "sin_cambios"

    return {
        "base": str(redondear(base)),
        "simulado": str(redondear(simulado)),
        "diferencia": str(diferencia),
        "porcentaje": None if porcentaje is None else str(porcentaje),  # flujo 7a / 5a
        "tendencia": tendencia,
    }


def aplicar(importe, ajuste):
    valor = leer_decimal(ajuste["valor"])
    cambio = importe * valor / 100 if ajuste["tipo"] == "porcentaje" else valor
    return redondear(importe + cambio if ajuste["sentido"] == "aumento" else importe - cambio)


def calcular(base, configuracion):
    validacion = validar(base, configuracion)

    if not validacion.valida:
        return None, validacion

    horizonte = configuracion.get("horizonte", 1)
    inflacion = leer_decimal(configuracion.get("inflacion_gastos")) or Decimal(0)
    tramos_de = {}  # clave -> [(desde, índice, ajuste)] ordenados por mes

    for indice, ajuste in enumerate(configuracion["ajustes"]):
        for clave in afectados(ajuste, base):
            tramos_de.setdefault(clave, []).append((desde_de(ajuste), indice, ajuste))
    for tramos in tramos_de.values():
        tramos.sort(key=lambda t: (t[0], t[1]))

    baja_de = {b["clave"]: desde_de(b) for b in configuracion.get("bajas", [])}
    factor_inflacion = 1 + inflacion / 100

    elementos = []
    filas_mes = [[] for _ in range(horizonte)]  # por mes: (tipo, moneda, importe simulado)

    for elemento in base["elementos"]:
        original = Decimal(elemento["importe"])
        tramos = tramos_de.get(elemento["clave"], [])
        baja = baja_de.get(elemento["clave"])
        con_ajustes = sin_inflacion = simulado_total = Decimal(0)
        # Último mes en que el elemento se paga: después de una baja los tramos ya no tienen efecto.
        ultimo_activo = horizonte if baja is None else min(horizonte, baja - 1)
        tramos_vigentes = [t for t in tramos if t[0] <= ultimo_activo]

        for mes in range(1, horizonte + 1):
            importe = original
            for desde, _, ajuste in tramos:
                if desde <= mes:
                    importe = aplicar(importe, ajuste)

            if importe < 0:  # salvaguarda (flujo 3a de CU-004-004)
                raise EscenarioError(f"Los ajustes sobre «{elemento['descripcion']}» generan un importe negativo en el mes {mes}.")

            if mes > ultimo_activo:
                # La baja quita el sueldo de base; los ajustes solo cuentan mientras se paga.
                con_ajustes += original
                importe = Decimal(0)
            else:
                con_ajustes += importe
            sin_inflacion += importe
            if elemento["tipo"] == "gasto" and mes > 1 and inflacion:
                importe = redondear(importe * factor_inflacion ** (mes - 1))

            simulado_total += importe
            filas_mes[mes - 1].append((elemento["tipo"], elemento["moneda"], importe))

        base_total = original * horizonte
        elementos.append({
            **{k: elemento[k] for k in ("clave", "tipo", "descripcion", "moneda")},
            "ajuste": None if not tramos_vigentes else {
                "indice": tramos_vigentes[0][1],
                "indices": [t[1] for t in tramos_vigentes],
                "descripcion": " y luego ".join(describir_ajuste(t[2]) for t in tramos_vigentes),
            },
            "baja": baja,
            # De dónde sale la diferencia: ajustes, baja y variación mensual (para explicar sin calcular en la IA).
            "efectos": {
                "ajustes": str(redondear(con_ajustes - base_total)),
                "baja": str(redondear(sin_inflacion - con_ajustes)),
                "inflacion": str(redondear(simulado_total - sin_inflacion)),
            },
            **variacion(base_total, simulado_total),
        })

    hipoteticos = []

    for hipotetico in configuracion["hipoteticos"]:
        importe = redondear(leer_decimal(hipotetico["importe"]))
        desde = desde_de(hipotetico)
        for mes in range(desde, horizonte + 1):
            filas_mes[mes - 1].append(("sueldo", hipotetico["moneda"], importe))
        hipoteticos.append({
            "nombre": hipotetico["nombre"].strip(), "moneda": hipotetico["moneda"], "importe": str(importe),
            "desde": desde, "acumulado": str(redondear(importe * (horizonte - desde + 1))),
        })

    filas_base = [(e["tipo"], e["moneda"], Decimal(e["importe"])) for e in base["elementos"]]

    def indicadores_de(base_filas, sim_filas):
        totales_base, totales_sim = totales_de(base_filas), totales_de(sim_filas)
        cero = {"sueldos": "0", "gastos": "0", "total": "0"}
        return {
            moneda: {
                clave: variacion(totales_base.get(moneda, cero)[clave], totales_sim.get(moneda, cero)[clave])
                for clave in ("sueldos", "gastos", "total")
            }
            for moneda in sorted(set(totales_base) | set(totales_sim))
        }

    meses = [
        {"mes": mes, "periodo": periodo_del_mes(base["periodo"], mes), "indicadores": indicadores_de(filas_base, filas)}
        for mes, filas in enumerate(filas_mes, start=1)
    ]
    acumulado_base = [(t, m, i * horizonte) for t, m, i in filas_base]
    indicadores = indicadores_de(acumulado_base, [fila for filas in filas_mes for fila in filas])

    return {
        "periodo": base["periodo"],
        "base_obtenida_at": base["obtenida_at"],
        "base_huella": huella(base["elementos"]),
        "configuracion_huella": huella(configuracion),
        "reglas": {"version": REGLAS_VERSION, "descripcion": REGLAS_DESCRIPCION},
        "calculado_at": timezone.now().isoformat(timespec="seconds"),
        "horizonte": horizonte,
        "hasta": periodo_del_mes(base["periodo"], horizonte),
        "elementos": elementos,
        "hipoteticos": hipoteticos,
        "meses": meses,
        "indicadores": indicadores,
    }, validacion


# =========================================================
# CU-004-005-001 Comparar con otros escenarios
# =========================================================

def comparar_con_otros(actual, otros):
    """
    actual: resultados del escenario actual (referencia).
    otros: lista de (escenario guardado, resultados).
    Diferencia = otro − actual; % = diferencia / actual × 100.
    """
    comparados, descartados = [], []

    for escenario, resultados in otros:
        motivo = None

        if not resultados or not resultados.get("indicadores"):
            motivo = "No tiene resultados completos."
        elif resultados.get("periodo") != actual["periodo"] or resultados.get("base_huella") != actual["base_huella"]:
            motivo = "Usa otra situación de base."
        elif resultados.get("reglas", {}).get("version") != REGLAS_VERSION:
            motivo = "Fue calculado con otra versión de las reglas."
        elif resultados.get("horizonte", 1) != actual.get("horizonte", 1):
            motivo = f"Proyecta {resultados.get('horizonte', 1)} mes(es) y el actual {actual.get('horizonte', 1)}."

        if motivo:
            descartados.append({"id": escenario.id, "nombre": escenario.nombre, "motivo": motivo})
            continue

        indicadores = {}

        for moneda in sorted(set(actual["indicadores"]) | set(resultados["indicadores"])):
            ref = actual["indicadores"].get(moneda, {})
            otro = resultados["indicadores"].get(moneda, {})
            indicadores[moneda] = {
                clave: variacion(ref.get(clave, {}).get("simulado", "0"), otro.get(clave, {}).get("simulado", "0"))
                for clave in ("sueldos", "gastos", "total")
            }

        comparados.append({
            "id": escenario.id,
            "nombre": escenario.nombre,
            "descripcion": escenario.descripcion,
            "configuracion": escenario.configuracion,
            "indicadores": indicadores,
        })

    return comparados, descartados


def parse_periodo(valor):
    try:
        return datetime.strptime(str(valor), "%Y-%m").date()
    except (TypeError, ValueError):
        raise EscenarioError("Seleccioná un período con formato AAAA-MM.")
