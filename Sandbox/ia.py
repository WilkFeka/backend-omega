"""
Patrón Adapter (de objetos) - "AsistenciaIA".

    Objetivo ............ IAsistenteIA
    Peticion() .......... generarPropuesta(instruccion, contexto)
                          generarExplicacion(contexto)
    Adaptador ........... OllamaAdapter
    Adaptable ........... ollama.Client  (librería externa, no se modifica)
    PeticionEspecifica() .. Client.chat(model, messages)
    Clientes ............ ProponerCambiosIA, ExplicarResultadosIA (services.py)

Los services del sandbox solo conocen IAsistenteIA y AsistenteNoDisponible.
Todo lo que depende de Ollama (cliente, modelo, formato de mensajes, errores
de la librería) queda encerrado en OllamaAdapter: cambiar de proveedor implica
escribir otro adaptador, sin tocar a los clientes.

La IA solo redacta o interpreta: los importes y porcentajes los calcula
siempre el sistema (escenario.py).
"""

import json

from abc import ABC, abstractmethod

from django.conf import settings


class AsistenteNoDisponible(Exception):
    """Única excepción de la IA que conocen los clientes (flujos 4c / 4a)."""


class AsistenteDemorado(AsistenteNoDisponible):
    """La IA está instalada pero no respondió a tiempo: se puede reintentar."""


class IAsistenteIA(ABC):
    """Interfaz objetivo: lo que el sandbox necesita de cualquier asistente."""

    @abstractmethod
    def generarPropuesta(self, instruccion: str, contexto: dict) -> str:
        """Devuelve un texto JSON con la propuesta de cambios."""

    @abstractmethod
    def generarExplicacion(self, contexto: dict) -> str:
        """Devuelve la explicación en lenguaje natural de los resultados."""


INSTRUCCIONES_PROPUESTA = """Sos el asistente de simulación de Omega SM, un sistema de gestión para PyMEs argentinas.
Tu tarea es traducir el pedido del usuario a cambios de un escenario simulado. NO calcules importes ni totales.

Operaciones admitidas (no existen otras):
1. Ajustes sobre sueldos o gastos de la situación de base:
   - alcance: "elementos" (lista de claves del contexto, por ejemplo "sueldo:12"; si no la encontrás, el apellido), "sueldos" (todos los sueldos), "gastos" (todos los gastos), "todo",
     "grupo" (sueldos de un grupo de empleados), "puesto" (sueldos de un puesto) o "categoria" (gastos de una categoría).
     Con "grupo", "puesto" o "categoria" completá "criterio" con el nombre EXACTO de la lista "grupos", "puestos" o "categorias_de_gasto" del contexto.
   - tipo: "porcentaje" o "fijo" (importe fijo que se suma o resta a CADA elemento afectado).
   - sentido: "aumento" o "disminucion".
   - valor: número positivo (sin signo ni símbolo).
   - desde: período "AAAA-MM" en que empieza a regir, copiado del "calendario" del contexto (el primero es el mes actual).
     Varios aumentos en distintos meses sobre lo mismo son "tramos": un ajuste por tramo, cada uno con su "desde".
2. Empleados hipotéticos (nuevas contrataciones): nombre descriptivo, importe salarial mensual (> 0), moneda ("ARS" o "USD") y "desde" (período "AAAA-MM" de alta).
3. Bajas simuladas: "empleado" (clave del sueldo o apellido) y "desde" (período "AAAA-MM" desde el que deja de cobrar). Sin indemnización.
4. "horizonte": cantidad de meses a proyectar (1 a 12) si el usuario la pide; si no, null.
5. "inflacion_gastos": si el usuario dice que los gastos suben X% por mes (mensual, inflación), poné X. Si no, null. NO lo conviertas en un ajuste.
6. Supuestos: UNA oración afirmativa y breve (máximo 25 palabras) con las hipótesis del escenario. Nunca escribas preguntas en "supuestos".

Reglas:
- Usá solo claves de elementos que existan en el contexto.
- Si el usuario nombra un grupo, un puesto o una categoría de gasto, usá ese alcance con su "criterio" (no listes los elementos uno por uno). Si lo que nombra no está en esas listas, explicalo en "aclaracion".
- Si el usuario nombra empleados o gastos concretos, usá SIEMPRE alcance "elementos" con las claves de ESOS elementos solamente (buscalas por apellido en la lista). Usá "sueldos" únicamente si pide TODOS los sueldos.
- Si el pedido es ambiguo o le falta información (por ejemplo, no dice cuánto), completá "aclaracion" con UNA pregunta y dejá las listas vacías.
- Si el pedido incluye algo que no se puede representar con las operaciones admitidas (indemnizaciones, aguinaldo, cargas sociales, impuestos, tipo de cambio, etc.), describilo en "no_admitidas".
- Respondé SOLO con el JSON pedido, en español.

Ejemplo. Pedido: "subir 5% los sueldos y sumar un operario de 800000"
{"aclaracion": null, "ajustes": [{"alcance": "sueldos", "elementos": [], "tipo": "porcentaje", "sentido": "aumento", "valor": 5, "descripcion": "Aumento general de sueldos"}], "hipoteticos": [{"nombre": "Operario", "importe": 800000, "moneda": "ARS"}], "supuestos": "Aumento salarial general y una nueva contratación desde el período de referencia.", "no_admitidas": []}

Ejemplo. Pedido: "bajar 3% el sueldo de Gómez" (en la lista: {"clave": "sueldo:41", "descripcion": "Gómez, Ana"})
{"aclaracion": null, "ajustes": [{"alcance": "elementos", "elementos": ["sueldo:41"], "tipo": "porcentaje", "sentido": "disminucion", "valor": 3, "descripcion": "Baja del sueldo de Gómez"}], "hipoteticos": [], "supuestos": "Reducción puntual del sueldo de Gómez.", "no_admitidas": []}

Ejemplo. Pedido: "10% más a los del grupo Taller y bajar 5% los servicios" (en el contexto: "grupos": ["Taller"], "categorias_de_gasto": ["Servicios"])
{"aclaracion": null, "ajustes": [{"alcance": "grupo", "criterio": "Taller", "elementos": [], "tipo": "porcentaje", "sentido": "aumento", "valor": 10, "descripcion": "Aumento al grupo Taller"}, {"alcance": "categoria", "criterio": "Servicios", "elementos": [], "tipo": "porcentaje", "sentido": "disminucion", "valor": 5, "descripcion": "Baja de servicios"}], "hipoteticos": [], "bajas": [], "horizonte": null, "inflacion_gastos": null, "supuestos": "Aumento para el grupo Taller y ahorro en servicios.", "no_admitidas": []}

Ejemplo. Calendario: ["2026-01 = enero 2026", "2026-02 = febrero 2026", "2026-03 = marzo 2026", "2026-04 = abril 2026", ...]
Pedido: "proyectá 6 meses: 5% a todos ahora y 4% más desde abril, gastos con 2% mensual, y Gómez se va desde marzo"
{"aclaracion": null, "ajustes": [{"alcance": "sueldos", "elementos": [], "tipo": "porcentaje", "sentido": "aumento", "valor": 5, "desde": "2026-01", "descripcion": "Primer tramo"}, {"alcance": "sueldos", "elementos": [], "tipo": "porcentaje", "sentido": "aumento", "valor": 4, "desde": "2026-04", "descripcion": "Segundo tramo"}], "hipoteticos": [], "bajas": [{"empleado": "sueldo:41", "desde": "2026-03"}], "horizonte": 6, "inflacion_gastos": 2, "supuestos": "Paritaria en dos tramos, inflación de gastos y salida de Gómez.", "no_admitidas": []}"""

INSTRUCCIONES_EXPLICACION = """Sos el asistente de simulación de Omega SM. Vas a recibir HECHOS ya calculados por el sistema sobre un escenario SIMULADO.
Escribí en español UN párrafo breve (4 a 6 oraciones), sin títulos ni viñetas, que interprete el escenario: qué cambios se configuraron, qué indicadores suben o bajan y qué factor pesa más.
Reglas estrictas:
- NO escribas importes en pesos ni en dólares: el sistema los muestra aparte. Podés mencionar porcentajes solo si aparecen en los hechos, copiados igual.
- Respetá el orden de peso que indican los hechos; no lo inventes.
- Los porcentajes de la masa salarial, los gastos y el costo total son del grupo completo: no los atribuyas a personas. Son costos, no ingresos.
- En las comparaciones, respetá exactamente qué escenario es más caro y cuál más barato.
- Las contrataciones hipotéticas NO reciben los cambios porcentuales.
- Mantené separadas las monedas. Si una variación figura como no calculable, decilo.
- Si algo no puede explicarse con los hechos, decilo. No des recomendaciones legales ni contables."""

ESQUEMA_PROPUESTA = {
    "type": "object",
    "properties": {
        "aclaracion": {"type": ["string", "null"], "maxLength": 200},
        "ajustes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "alcance": {"type": "string", "enum": ["elementos", "sueldos", "gastos", "todo", "grupo", "puesto", "categoria"]},
                    "criterio": {"type": ["string", "null"], "maxLength": 100},
                    "elementos": {"type": "array", "items": {"type": "string"}},
                    "tipo": {"type": "string", "enum": ["porcentaje", "fijo"]},
                    "sentido": {"type": "string", "enum": ["aumento", "disminucion"]},
                    "valor": {"type": "number"},
                    "desde": {"type": "string", "maxLength": 20},
                    "descripcion": {"type": "string", "maxLength": 120},
                },
                "required": ["alcance", "tipo", "sentido", "valor"],
            },
        },
        "hipoteticos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "nombre": {"type": "string", "maxLength": 80},
                    "importe": {"type": "number"},
                    "moneda": {"type": "string"},
                    "desde": {"type": "string", "maxLength": 20},
                },
                "required": ["nombre", "importe", "moneda"],
            },
        },
        "bajas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "empleado": {"type": "string", "maxLength": 80},
                    "desde": {"type": "string", "maxLength": 20},
                },
                "required": ["empleado"],
            },
        },
        "horizonte": {"type": ["integer", "null"], "minimum": 1, "maximum": 12},
        "inflacion_gastos": {"type": ["number", "null"]},
        "supuestos": {"type": "string", "maxLength": 240},
        "no_admitidas": {"type": "array", "items": {"type": "string", "maxLength": 160}, "maxItems": 5},
    },
    "required": ["ajustes", "hipoteticos", "supuestos", "no_admitidas"],
}


class OllamaAdapter(IAsistenteIA):
    """
    Adaptador de objetos: guarda una instancia de ollama.Client en `cliente`
    y le delega cada pedido, en lugar de heredar de la librería.
    """

    def __init__(self, cliente=None, modelo=None):
        if cliente is None:
            from ollama import Client  # import diferido: el sistema funciona aunque falte la librería

            cliente = Client(host=settings.OLLAMA_HOST, timeout=settings.OLLAMA_TIMEOUT)

        self.cliente = cliente
        self.modelo = modelo or settings.OLLAMA_MODEL

    # ---------- Peticiones de la interfaz objetivo ----------

    def generarPropuesta(self, instruccion, contexto):
        mensajes = self.armarMensajes(INSTRUCCIONES_PROPUESTA, contexto, instruccion)
        return self.pedir(mensajes, formato=ESQUEMA_PROPUESTA, temperatura=0.1, maximo_tokens=900)

    def generarExplicacion(self, contexto):
        mensajes = self.armarMensajes(INSTRUCCIONES_EXPLICACION, contexto)
        return self.pedir(mensajes, temperatura=0.1, maximo_tokens=500)

    # ---------- Traducción de ida y de vuelta ----------

    def armarMensajes(self, instrucciones, contexto, instruccion=None):
        """Ida: instrucción + contexto del dominio -> mensajes de chat()."""
        compacto = json.dumps(contexto, ensure_ascii=False, default=str, separators=(",", ":"))
        contenido = "Contexto del escenario (JSON):\n" + compacto

        if instruccion is not None:
            contenido += f"\n\nPedido del usuario:\n{instruccion}"

        return [
            {"role": "system", "content": instrucciones},
            {"role": "user", "content": contenido},
        ]

    def leerRespuesta(self, respuesta):
        """Vuelta: extrae el texto de message.content."""
        mensaje = respuesta["message"] if isinstance(respuesta, dict) else respuesta.message
        contenido = mensaje["content"] if isinstance(mensaje, dict) else mensaje.content
        return (contenido or "").strip()

    def pedir(self, mensajes, formato=None, temperatura=0.2, maximo_tokens=700):
        try:
            respuesta = self.cliente.chat(
                model=self.modelo,
                messages=mensajes,
                format=formato,
                options={"temperature": temperatura, "num_predict": maximo_tokens},
                keep_alive=settings.OLLAMA_KEEP_ALIVE,
            )
        except Exception as exc:
            # Conexión rechazada, tiempo agotado, modelo inexistente, etc.:
            # los clientes solo ven un error del dominio.
            raise self.traducir_error(exc) from exc

        return self.leerRespuesta(respuesta)

    def precalentar(self):
        """
        Carga el modelo y deja procesadas las instrucciones de la propuesta, que
        son la parte más larga y siempre igual del pedido. Ollama reutiliza ese
        prefijo, así la primera propuesta real solo procesa el contexto y el pedido.
        """
        mensajes = [{"role": "system", "content": INSTRUCCIONES_PROPUESTA}, {"role": "user", "content": ""}]
        try:
            self.cliente.chat(model=self.modelo, messages=mensajes, options={"num_predict": 1}, keep_alive=settings.OLLAMA_KEEP_ALIVE)
        except Exception:
            pass  # es solo una optimización: si falla, la consulta real informa el error

    def traducir_error(self, exc):
        texto = str(exc).lower()

        if "not found" in texto and "model" in texto:
            return AsistenteNoDisponible(f"El modelo de IA «{self.modelo}» no está instalado en el servidor.")
        if "timed out" in texto or "timeout" in texto:
            return AsistenteDemorado(
                "La asistencia de IA tardó demasiado en responder. El servidor puede estar ocupado: "
                "reintentá en unos segundos o continuá con la configuración manual."
            )

        return AsistenteNoDisponible("La asistencia de IA no está disponible en este momento.")


def obtener_asistente() -> IAsistenteIA:
    """Punto único donde se elige el proveedor. Los tests lo reemplazan por uno falso."""
    return OllamaAdapter()
