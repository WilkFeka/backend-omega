"""
Clientes del Adapter "AsistenciaIA": ProponerCambiosIA (CU-004-002-002) y
ExplicarResultadosIA (CU-004-006).

Dependen solo de IAsistenteIA y de AsistenteNoDisponible. Evaluar si una
propuesta o una explicación es aceptable les corresponde a ellos, no al
adaptador.
"""

import json
import re
import unicodedata

from decimal import ROUND_HALF_UP, Decimal

from .escenario import (
    ALCANCES,
    CRITERIOS,
    MONEDAS,
    SENTIDOS,
    TIPOS,
    HORIZONTE_MAXIMO,
    EscenarioError,
    afectados,
    describir_ajuste,
    desde_de,
    leer_decimal,
    leer_entero,
    periodo_del_mes,
    validar,
)
from .ia import AsistenteDemorado, AsistenteNoDisponible, IAsistenteIA


class PropuestaNoUtilizable(EscenarioError):
    """Flujo 5a: la IA respondió, pero no con algo representable."""

    def __init__(self, mensaje):
        super().__init__(mensaje, 422)


class ExplicacionInconsistente(EscenarioError):
    """Flujo 4b de CU-004-006."""

    def __init__(self, mensaje):
        super().__init__(mensaje, 422)


def plano(numero):
    """Decimal sin notación científica: 1E+1 -> '10', 9E+5 -> '900000'."""
    texto = format(numero.normalize(), "f")
    return texto.rstrip("0").rstrip(".") if "." in texto else texto


def importe_ar(valor, moneda="ARS"):
    numero = Decimal(str(valor)).quantize(Decimal("0.01"))
    entero, decimales = f"{abs(numero):,.2f}".split(".")
    signo = "-" if numero < 0 else ""
    return f"{signo}{'US$' if moneda == 'USD' else '$'} {entero.replace(',', '.')},{decimales}"


def porcentaje_ar(valor):
    if valor is None:
        return "no calculable (el importe de base es cero)"
    numero = Decimal(str(valor))
    return f"{'+' if numero > 0 else ''}{str(numero).replace('.', ',')} %"


NOMBRES = {"sueldos": "Sueldos", "gastos": "Gastos", "total": "Total (sueldos + gastos)"}
MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre")


def nombre_mes(periodo):
    anio, mes = periodo.split("-")
    return f"{MESES[int(mes) - 1]} {anio}"


def horizonte_texto(resultados):
    """«agosto 2026» o «agosto 2026 a enero 2027 (6 meses, importes acumulados)»."""
    horizonte = resultados.get("horizonte", 1)
    if horizonte == 1:
        return nombre_mes(resultados["periodo"])
    return f"{nombre_mes(resultados['periodo'])} a {nombre_mes(resultados['hasta'])} ({horizonte} meses, importes acumulados)"


def nombres_de(resultados):
    return {e["clave"]: e["descripcion"] for e in resultados["elementos"]}


def describir_baja(baja, resultados):
    nombre = nombres_de(resultados).get(baja.get("clave"), baja.get("clave"))
    desde = desde_de(baja) or 1
    return f"baja de «{nombre}»" + (f" desde el mes {desde}" if desde > 1 else "")


def describir_inflacion(configuracion):
    valor = leer_decimal(configuracion.get("inflacion_gastos"))
    return None if not valor else f"variación mensual de gastos de {plano(valor).replace('.', ',')} % acumulativa"


def describir_cambio(ajuste, resultados):
    """«+8 % sobre Boja, Diego» en lugar de «+8 % sobre 1 elemento(s)»."""
    cambio = describir_ajuste(ajuste)
    if ajuste.get("alcance") == "elementos":
        nombres = nombres_de(resultados)
        desde = desde_de(ajuste) or 1
        cambio = (cambio.split(" sobre ")[0] + " sobre " + ", ".join(nombres.get(c, c) for c in ajuste["elementos"])
                  + (f" desde el mes {desde}" if desde > 1 else ""))
    return cambio


def hechos_del_escenario(configuracion, resultados, comparacion=None):
    """Frases ya calculadas por el sistema. La IA solo las conecta y redacta."""
    hechos = [f"Período simulado: {horizonte_texto(resultados)}. Son resultados SIMULADOS; los registros reales no cambian."]

    for ajuste in configuracion["ajustes"]:
        hechos.append(f"Cambio configurado: {describir_cambio(ajuste, resultados)}.")
    for baja in configuracion.get("bajas", []):
        hechos.append(f"Cambio configurado: {describir_baja(baja, resultados)}.")
    if describir_inflacion(configuracion):
        hechos.append(f"Cambio configurado: {describir_inflacion(configuracion)}.")

    for hipotetico in resultados["hipoteticos"]:
        desde = hipotetico.get("desde", 1)
        hechos.append(
            f"Empleado hipotético «{hipotetico['nombre']}»: {importe_ar(hipotetico['importe'], hipotetico['moneda'])} por mes"
            + (f" desde el mes {desde}" if desde > 1 else "")
            + (f", {importe_ar(hipotetico['acumulado'], hipotetico['moneda'])} en el horizonte" if resultados.get("horizonte", 1) > 1 else "")
            + "; los ajustes no se le aplican."
        )

    if configuracion["supuestos"]:
        hechos.append(f"Supuestos del usuario: {configuracion['supuestos']}")

    for moneda, valores in resultados["indicadores"].items():
        for clave, v in valores.items():
            hechos.append(
                f"{NOMBRES[clave]} en {moneda}: base {importe_ar(v['base'], moneda)}, simulado {importe_ar(v['simulado'], moneda)}, "
                f"diferencia {importe_ar(v['diferencia'], moneda)}, variación {porcentaje_ar(v['porcentaje'])}."
            )

    if resultados.get("horizonte", 1) > 1:
        for mes in resultados["meses"]:
            for moneda, valores in mes["indicadores"].items():
                total = valores["total"]
                hechos.append(
                    f"Mes {mes['mes']} ({nombre_mes(mes['periodo'])}), total en {moneda}: {importe_ar(total['simulado'], moneda)} "
                    f"({porcentaje_ar(total['porcentaje'])} contra la base)."
                )

    modificados = [e for e in resultados["elementos"] if e["ajuste"] or e.get("baja")]
    for e in modificados[:8]:
        causas = [describir_cambio(configuracion["ajustes"][i], resultados) for i in (e["ajuste"] or {}).get("indices", [])]
        if e.get("baja"):
            causas.append(describir_baja({"clave": e["clave"], "desde": e["baja"]}, resultados))
        hechos.append(
            f"«{e['descripcion']}» ({e['tipo']}): pasa de {importe_ar(e['base'], e['moneda'])} a {importe_ar(e['simulado'], e['moneda'])} "
            f"por {' y '.join(f'«{c}»' for c in causas)}."
        )
    if len(modificados) > 8:
        hechos.append(f"Hay {len(modificados) - 8} elementos modificados más con el mismo criterio.")

    for otro in comparacion or []:
        for moneda, valores in otro["indicadores"].items():
            total = valores["total"]
            hechos.append(
                f"Escenario guardado «{otro['nombre']}» comparado con el actual, total en {moneda}: "
                f"{importe_ar(total['simulado'], moneda)} contra {importe_ar(total['base'], moneda)}, "
                f"diferencia {importe_ar(total['diferencia'], moneda)} ({porcentaje_ar(total['porcentaje'])})."
            )

    return hechos


def hechos_para_redactar(configuracion, resultados, comparacion=None):
    """
    Lo que recibe la IA para redactar: qué cambió, en qué sentido y qué pesó
    más, SIN importes. Las cifras las muestra el sistema (ver hechos_del_escenario);
    así un modelo chico no puede atribuir un importe al elemento equivocado.
    """
    horizonte = resultados.get("horizonte", 1)
    hechos = ["Son resultados SIMULADOS de COSTOS de la empresa (no ingresos); los registros reales no cambian."]
    if horizonte > 1:
        hechos.append(f"Es una proyección de {horizonte} meses ({horizonte_texto(resultados)}): los porcentajes comparan el acumulado contra repetir la base cada mes.")
    aportes = {}
    etiquetas = {
        "sueldos": "La masa salarial completa (todos los empleados y contrataciones)",
        "gastos": "Los gastos",
        "total": "El costo total (sueldos + gastos)",
    }

    def sumar(moneda, quien, importe):
        if importe:
            aportes[(moneda, quien)] = aportes.get((moneda, quien), Decimal(0)) + Decimal(str(importe))

    cambios = {i: describir_cambio(a, resultados) for i, a in enumerate(configuracion["ajustes"])}
    for cambio in cambios.values():
        hechos.append(f"Cambio configurado: {cambio}.")
    for baja in configuracion.get("bajas", []):
        hechos.append(f"Cambio configurado: {describir_baja(baja, resultados)} (su sueldo deja de pagarse; no incluye indemnización).")
    if describir_inflacion(configuracion):
        hechos.append(f"Cambio configurado: {describir_inflacion(configuracion)}.")

    for e in resultados["elementos"]:
        efectos = e.get("efectos") or {"ajustes": e["diferencia"], "baja": "0", "inflacion": "0"}
        if e["ajuste"]:
            indices = e["ajuste"].get("indices", [e["ajuste"]["indice"]])
            quien = " junto con ".join(f"el cambio «{cambios[i]}»" for i in indices)
            sumar(e["moneda"], quien, efectos["ajustes"])
        if e.get("baja"):
            sumar(e["moneda"], f"la {describir_baja({'clave': e['clave'], 'desde': e['baja']}, resultados)}", efectos["baja"])
        sumar(e["moneda"], "la variación mensual de gastos", efectos["inflacion"])

    for h in resultados["hipoteticos"]:
        desde = h.get("desde", 1)
        hechos.append(
            f"Nueva contratación hipotética «{h['nombre']}»" + (f" desde el mes {desde}" if desde > 1 else "")
            + ": suma su sueldo al total; los cambios porcentuales no se le aplican."
        )
        sumar(h["moneda"], f"la contratación hipotética «{h['nombre']}»", h.get("acumulado", h["importe"]))

    if configuracion["supuestos"]:
        hechos.append(f"Supuestos del usuario: {configuracion['supuestos']}")

    for moneda, valores in resultados["indicadores"].items():
        for clave, v in valores.items():
            sentido = {"aumento": "aumenta", "disminucion": "disminuye"}.get(v["tendencia"], "no cambia")
            variacion = "" if v["tendencia"] == "sin_cambios" else f" un {porcentaje_ar(v['porcentaje'])}"
            hechos.append(f"{etiquetas[clave]} en {moneda} {sentido}{variacion}.")

        sin_cambios = [e["descripcion"] for e in resultados["elementos"] if e["moneda"] == moneda and e["tendencia"] == "sin_cambios"]
        if sin_cambios and len(sin_cambios) <= 8:
            hechos.append(f"Quedan sin cambios en {moneda}: " + ", ".join(sin_cambios) + ".")

        orden = sorted(((abs(d), quien, d) for (m, quien), d in aportes.items() if m == moneda and d), reverse=True)
        if len(orden) > 1:
            hechos.append(
                f"Lo que más pesa en la variación en {moneda}, de mayor a menor: "
                + "; ".join(f"{q} ({'suma' if d > 0 else 'resta'})" for _, q, d in orden) + "."
            )
        elif orden:
            hechos.append(f"Toda la variación en {moneda} se explica por {orden[0][1]}.")

    if horizonte > 1:
        for moneda in resultados["indicadores"]:
            ultimo = resultados["meses"][-1]["indicadores"].get(moneda, {}).get("total")
            if ultimo:
                sentido = {"aumento": "por encima", "disminucion": "por debajo"}.get(ultimo["tendencia"], "igual a")
                hechos.append(f"En el último mes ({nombre_mes(resultados['hasta'])}) el costo total en {moneda} queda {sentido} de la base ({porcentaje_ar(ultimo['porcentaje'])}).")

    for otro in comparacion or []:
        for moneda, valores in otro["indicadores"].items():
            total = valores["total"]
            # Se dice en los dos sentidos: los modelos chicos tienden a invertir comparaciones.
            if total["tendencia"] == "aumento":
                frase = (f"El escenario guardado «{otro['nombre']}» cuesta MÁS que el actual en {moneda} "
                         f"({porcentaje_ar(total['porcentaje'])}); o sea, el escenario actual es MÁS BARATO que «{otro['nombre']}».")
            elif total["tendencia"] == "disminucion":
                frase = (f"El escenario guardado «{otro['nombre']}» cuesta MENOS que el actual en {moneda} "
                         f"({porcentaje_ar(total['porcentaje'])}); o sea, el escenario actual es MÁS CARO que «{otro['nombre']}».")
            else:
                frase = f"El escenario guardado «{otro['nombre']}» cuesta lo mismo que el actual en {moneda}."
            hechos.append(frase)

    return hechos


def contexto_base(base, configuracion):
    return {
        "periodo": base["periodo"],
        # Sin importes ni monedas: la IA no calcula, solo identifica a qué elementos se refiere el pedido.
        # Cuanto más corto el contexto, antes responde el modelo en un servidor sin GPU.
        "elementos": [
            {k: e[k] for k in ("clave", "descripcion", "grupo", "puesto", "categoria") if e.get(k)}
            for e in base["elementos"]
        ],
        "grupos": base.get("criterios", {}).get("grupo", []),
        "puestos": base.get("criterios", {}).get("puesto", []),
        "categorias_de_gasto": base.get("criterios", {}).get("categoria", []),
        # Para traducir "en marzo" o "a partir de octubre" al número de mes del horizonte.
        "calendario": [
            f"{periodo_del_mes(base['periodo'], mes)} = {nombre_mes(periodo_del_mes(base['periodo'], mes))}"
            for mes in range(1, HORIZONTE_MAXIMO + 1)
        ],
        "configuracion_actual": {
            "horizonte_meses": configuracion.get("horizonte", 1),
            "ajustes": [describir_ajuste(a) for a in configuracion["ajustes"]],
            "hipoteticos": configuracion["hipoteticos"],
            "bajas": [b.get("clave") for b in configuracion.get("bajas", [])],
            "supuestos": configuracion["supuestos"],
        },
    }


class ProponerCambiosIA:

    def __init__(self, asistente: IAsistenteIA):
        self.asistente = asistente

    def ejecutar(self, instruccion, base, configuracion):
        instruccion = str(instruccion or "").strip()

        if len(instruccion) < 5:
            raise EscenarioError("Describí los cambios que querés evaluar.")

        texto = self.asistente.generarPropuesta(instruccion[:1500], contexto_base(base, configuracion))

        try:
            datos = json.loads(texto)
        except (TypeError, ValueError):
            raise PropuestaNoUtilizable("La IA no devolvió una propuesta utilizable. Reintentá o reformulá el pedido.")

        if not isinstance(datos, dict):
            raise PropuestaNoUtilizable("La IA no devolvió una propuesta utilizable. Reintentá o reformulá el pedido.")

        no_admitidas = [str(item) for item in datos.get("no_admitidas") or [] if str(item).strip()]
        aclaracion = str(datos.get("aclaracion") or "").strip() or None
        ajustes = self.depurar([self.normalizar_ajuste(a, base) for a in datos.get("ajustes") or [] if isinstance(a, dict)])
        hipoteticos = [self.normalizar_hipotetico(h, base) for h in datos.get("hipoteticos") or [] if isinstance(h, dict)]
        bajas = self.normalizar_bajas(datos.get("bajas") or [], base)
        inflacion = leer_decimal(datos.get("inflacion_gastos"))
        inflacion = plano(inflacion) if inflacion else None
        supuestos = str(datos.get("supuestos") or "").strip()
        vacia = {"ajustes": [], "hipoteticos": [], "bajas": [], "horizonte": None, "inflacion_gastos": None}

        if aclaracion and not (ajustes or hipoteticos or bajas or inflacion):
            # 4a: hace falta aclarar antes de proponer
            return {"aclaracion": aclaracion, "no_admitidas": no_admitidas, **vacia, "supuestos": ""}

        if not (ajustes or hipoteticos or bajas or inflacion):
            if no_admitidas:
                # 4b: todo lo pedido está fuera de las operaciones admitidas
                return {"aclaracion": None, "no_admitidas": no_admitidas, **vacia, "supuestos": supuestos}
            raise PropuestaNoUtilizable("La IA no encontró cambios para proponer. Reformulá el pedido con más detalle.")

        # Horizonte: el que pidió el usuario; si no dijo, el actual, extendido si algún cambio empieza después.
        actual = configuracion.get("horizonte", 1)
        pedido = leer_entero(datos.get("horizonte"))
        meses_usados = [desde_de(x) or 1 for x in (*ajustes, *hipoteticos, *bajas)]
        horizonte = pedido if pedido else max([actual, *meses_usados])
        if inflacion and horizonte == 1:
            horizonte = HORIZONTE_MAXIMO  # una variación mensual sin horizonte definido: se proyecta un año

        # 5: la propuesta debe usar operaciones admitidas y elementos de la base.
        prueba = {
            "ajustes": ajustes, "hipoteticos": hipoteticos, "bajas": bajas, "supuestos": supuestos,
            "horizonte": horizonte, "inflacion_gastos": inflacion or "",
        }
        validacion = validar(base, prueba)

        if not validacion.valida:
            detalle = "; ".join(dict.fromkeys(e["mensaje"] for e in validacion.errores))
            raise PropuestaNoUtilizable(f"La propuesta de la IA no es válida ({detalle}). Reintentá o reformulá el pedido.")

        # Indica si cada ajuste agrega uno nuevo o reemplaza uno existente (mismo elemento y mismo mes).
        existentes = set()
        for ajuste in configuracion["ajustes"]:
            existentes.update((clave, desde_de(ajuste)) for clave in afectados(ajuste, base))

        for ajuste in ajustes:
            propios = {(clave, desde_de(ajuste)) for clave in afectados(ajuste, base)}
            ajuste["modo"] = "reemplaza" if existentes & propios else "agrega"
            ajuste["resumen"] = describir_ajuste(ajuste)

        return {
            "aclaracion": None,
            "no_admitidas": no_admitidas,
            "ajustes": ajustes,
            "hipoteticos": hipoteticos,
            "bajas": bajas,
            "horizonte": horizonte if horizonte != actual else None,
            "inflacion_gastos": inflacion,
            "supuestos": supuestos,
        }

    def normalizar_bajas(self, bajas, base):
        """Cada baja nombra a un empleado (clave o apellido); se resuelve a su sueldo en la base."""
        sueldos = {e["clave"] for e in base["elementos"] if e["tipo"] == "sueldo"}
        resultado = []
        for baja in bajas:
            if not isinstance(baja, dict):
                continue
            claves = [c for c in self.resolver_elementos([baja.get("empleado") or baja.get("clave") or ""], base) if c in sueldos]
            for clave in claves or [str(baja.get("empleado") or baja.get("clave") or "")]:
                resultado.append({"clave": clave, "desde": self.resolver_mes(baja.get("desde"), base), "origen": "ia"})
        return resultado

    def resolver_mes(self, valor, base):
        """
        Traduce el inicio de un cambio a número de mes del horizonte (1 = período de base).
        Acepta "2026-11", "noviembre", "noviembre 2026" o el número de mes del horizonte.
        Un mes anterior a la base queda en 0 para que la validación lo rechace.
        """
        texto = sin_acentos(str(valor or "").strip())
        if not texto:
            return 1
        if texto.isdigit():
            return int(texto)

        for mes in range(1, HORIZONTE_MAXIMO + 1):
            periodo = periodo_del_mes(base["periodo"], mes)
            if texto == periodo or texto in (nombre_mes(periodo), nombre_mes(periodo).split()[0]):
                return mes

        anio, numero = (texto.split("-") + [""])[:2]
        if anio.isdigit() and numero.isdigit():
            base_anio, base_mes = (int(x) for x in base["periodo"].split("-"))
            return max(0, (int(anio) - base_anio) * 12 + int(numero) - base_mes + 1)
        return 0

    def normalizar_ajuste(self, ajuste, base):
        tipo = ajuste.get("tipo") if ajuste.get("tipo") in TIPOS else None
        alcance = ajuste.get("alcance") if ajuste.get("alcance") in ALCANCES else None
        valor = leer_decimal(ajuste.get("valor"))
        normalizado = {
            "alcance": alcance,
            "elementos": self.resolver_elementos(ajuste.get("elementos") or [], base) if alcance == "elementos" else [],
            "criterio": self.resolver_criterio(alcance, ajuste.get("criterio"), base) if alcance in CRITERIOS else None,
            "tipo": tipo,
            "sentido": ajuste.get("sentido") if ajuste.get("sentido") in SENTIDOS else None,
            "valor": None if valor is None else plano(abs(valor)),
            "desde": self.resolver_mes(ajuste.get("desde"), base),
            "descripcion": str(ajuste.get("descripcion") or "").strip()[:200],
            "origen": "ia",
        }

        if tipo == "fijo":
            monedas = {e["moneda"] for e in base["elementos"] if e["clave"] in afectados(normalizado, base)}
            normalizado["moneda"] = monedas.pop() if len(monedas) == 1 else None

        return normalizado

    def resolver_criterio(self, alcance, texto, base):
        """«taller», «Taller » o «TALLER» -> el nombre tal como figura en la base. Si no existe, queda tal cual y lo rechaza la validación."""
        texto = str(texto or "").strip()
        for disponible in base.get("criterios", {}).get(alcance, []):
            if sin_acentos(disponible) == sin_acentos(texto):
                return disponible
        return texto or None

    def resolver_elementos(self, referencias, base):
        """
        Acepta claves exactas o nombres ("Peñaloza", "Boja Diego"): los modelos
        chicos aciertan más con nombres que con claves. Un nombre ambiguo o
        inexistente se deja tal cual para que la validación lo rechace.
        """
        claves = {e["clave"] for e in base["elementos"]}
        resueltas = []

        for referencia in referencias:
            referencia = str(referencia).strip()

            if referencia in claves:
                resueltas.append(referencia)
                continue

            palabras = sin_acentos(referencia).replace(",", " ").split()
            coincidencias = [
                e["clave"] for e in base["elementos"]
                if palabras and all(p in sin_acentos(e["descripcion"]).replace(",", " ").split() for p in palabras)
            ]
            resueltas.extend(coincidencias if coincidencias else [referencia])

        return list(dict.fromkeys(resueltas))

    def depurar(self, ajustes):
        """Si la misma variación viene puntual y general, se queda la puntual (el pedido nombró elementos)."""
        puntuales = {(a["tipo"], a["sentido"], a["valor"], a["desde"]) for a in ajustes if a["alcance"] == "elementos"}
        generales = ("sueldos", "gastos", "todo")  # grupo/puesto/categoría ya son acotados: no se descartan
        return [a for a in ajustes if a["alcance"] not in generales or (a["tipo"], a["sentido"], a["valor"], a["desde"]) not in puntuales]

    def normalizar_hipotetico(self, hipotetico, base):
        importe = leer_decimal(hipotetico.get("importe"))
        moneda = str(hipotetico.get("moneda") or "ARS").upper()
        return {
            "nombre": str(hipotetico.get("nombre") or "").strip()[:120],
            "importe": None if importe is None else plano(importe),
            "moneda": moneda if moneda in MONEDAS else None,
            "desde": self.resolver_mes(hipotetico.get("desde"), base),
            "origen": "ia",
        }


def sin_acentos(texto):
    return "".join(c for c in unicodedata.normalize("NFD", str(texto).lower()) if unicodedata.category(c) != "Mn")


PORCENTAJE = re.compile(r"(-?\d+(?:[.,]\d+)?)\s?%")


class ExplicarResultadosIA:

    def __init__(self, asistente: IAsistenteIA):
        self.asistente = asistente

    def ejecutar(self, base, configuracion, resultados, comparacion=None):
        contexto = {"hechos": hechos_para_redactar(configuracion, resultados, comparacion)}
        ultimo_error = None

        # Un reintento interno: los modelos chicos a veces se desvían.
        for _ in range(2):
            texto = self.asistente.generarExplicacion(contexto)

            try:
                if not texto:
                    raise ExplicacionInconsistente("La IA devolvió una explicación vacía. Reintentá.")
                self.verificar_cifras(texto, resultados, configuracion, comparacion)
                break
            except ExplicacionInconsistente as exc:
                ultimo_error = exc
        else:
            raise ultimo_error

        return {
            "texto": texto,
            "configuracion_huella": resultados["configuracion_huella"],
            "periodo": resultados["periodo"],
            "monedas": list(resultados["indicadores"]),
            "escenarios": [c["nombre"] for c in comparacion or []],
            # Las cifras no las escribe la IA: se muestran tal como las calculó el sistema.
            "cifras": hechos_del_escenario(configuracion, resultados, comparacion)[1:],
        }

    def verificar_cifras(self, texto, resultados, configuracion, comparacion):
        """
        Flujo 4b: la IA no escribe importes (salvo el valor de un ajuste fijo) y
        cada porcentaje que menciona tiene que existir en lo calculado. Si no, se descarta.
        """
        porcentajes, importes = set(), set()

        def sumar(conjunto, valor):
            if valor is not None:
                conjunto.add(abs(Decimal(str(valor))))

        def sumar_variacion(v):
            sumar(porcentajes, v["porcentaje"])

        for valores in resultados["indicadores"].values():
            for v in valores.values():
                sumar_variacion(v)
        for mes in resultados.get("meses", []):
            for valores in mes["indicadores"].values():
                for v in valores.values():
                    sumar_variacion(v)
        sumar(porcentajes, leer_decimal(configuracion.get("inflacion_gastos")))
        for e in resultados["elementos"]:
            sumar_variacion(e)
        for a in configuracion["ajustes"]:
            sumar(porcentajes if a.get("tipo") == "porcentaje" else importes, leer_decimal(a.get("valor")))
        for c in comparacion or []:
            for valores in c["indicadores"].values():
                for v in valores.values():
                    sumar_variacion(v)

        inventado = ExplicacionInconsistente(
            "La explicación generada menciona cifras que no coinciden con los resultados calculados. Reintentá."
        )

        for encontrado in PORCENTAJE.findall(texto):
            numero = abs(Decimal(normalizar_numero(encontrado)))
            # Se acepta redondeado a los decimales que escribió ("8 %" por 8,06 %), nunca otro valor (8,04 %).
            escala = Decimal(1).scaleb(numero.as_tuple().exponent)
            if not any(p.quantize(escala, rounding=ROUND_HALF_UP) == numero for p in porcentajes):
                raise inventado

        sin_porcentajes = PORCENTAJE.sub(" ", texto)

        for encontrado in NUMERO.findall(sin_porcentajes):
            numero = abs(Decimal(normalizar_numero(encontrado)))
            if numero < 1000 or Decimal(1900) <= numero <= Decimal(2100):
                continue  # cantidades, meses y años
            if not any(abs(numero - i) <= 1 for i in importes):
                raise inventado


NUMERO = re.compile(r"\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?")


def normalizar_numero(texto):
    """'1.234.567,89', '1,234,567.89', '15,04' o '15.04' -> '1234567.89' / '15.04'."""
    texto = texto.strip()
    separadores = [c for c in texto if c in ".,"]

    if not separadores:
        return texto

    ultimo = max(texto.rfind("."), texto.rfind(","))
    decimales = len(texto) - ultimo - 1

    if decimales in (1, 2):
        entero = re.sub(r"[.,]", "", texto[:ultimo])
        return f"{entero}.{texto[ultimo + 1:]}"

    return re.sub(r"[.,]", "", texto)


__all__ = ["ProponerCambiosIA", "ExplicarResultadosIA", "AsistenteNoDisponible", "AsistenteDemorado", "PropuestaNoUtilizable", "ExplicacionInconsistente"]
