"""
CU-003 Consultar dashboard histórico.

Patrón de diseño: Composite ("AgrupacionDeImportes").

    Componente            -> ComponenteImporte
    Operacion()           -> importePorMoneda(), descripcion()
    Hoja                  -> LiquidacionSueldo (Salary), ReintegroIVA (VatRefundDetail),
                             Prestamo (Loan), Gasto (Expense)
                             todas a través de RegistroAdministrativo
    Compuesto             -> GrupoImportes
    hijos                 -> GrupoImportes.hijos
    Añadir(Componente)    -> GrupoImportes.agregar(componente)
    ObtenerHijo(int)      -> GrupoImportes.obtenerHijos()   (devuelve la lista completa)
    Eliminar(Componente)  -> no existe: el árbol se arma en cada consulta y se descarta
    Cliente               -> AgruparPorPeriodo, CompararPeriodos, DesglosarVariacion

Variante segura: agregar() y obtenerHijos() están solo en el compuesto,
porque las hojas son modelos persistidos que no deben aceptar hijos.

Un registro suelto y un grupo (un componente, un rubro o un período
completo) responden la misma pregunta: «¿cuánto suman, por moneda?». Así el
total de un grupo siempre coincide con la suma de sus partes, que es lo que
exige el desglose de una variación (CU-003-005-001).

Nota de implementación: las hojas son modelos de Django, cuya metaclase no
se puede combinar con ABCMeta. Por eso la interfaz se declara con métodos
que lanzan NotImplementedError en lugar de @abstractmethod.
"""

from decimal import Decimal


CERO = Decimal("0.00")


def sumar_por_moneda(importes):
    """Suma diccionarios {moneda: importe}. Un diccionario vacío cuenta como cero."""
    total = {}

    for importe in importes:
        for moneda, valor in importe.items():
            total[moneda] = total.get(moneda, CERO) + valor

    return total


# =========================================================
# COMPONENTE
# =========================================================

class ComponenteImporte:
    """Interfaz común a registros y grupos."""

    def importePorMoneda(self):
        """Devuelve {moneda: importe}. Sin movimientos, un diccionario vacío."""
        raise NotImplementedError

    def descripcion(self):
        raise NotImplementedError

    def claveComponente(self):
        """Identifica al componente para compararlo entre períodos."""
        raise NotImplementedError


# =========================================================
# HOJA (clase abstracta intermedia)
# =========================================================

class RegistroAdministrativo(ComponenteImporte):
    """
    Base de las cuatro hojas. Implementa importePorMoneda() una sola vez;
    cada modelo solo define qué importe computa y a qué período, componente
    y moneda pertenece.
    """

    rubro_dashboard = None

    def importePorMoneda(self):
        return {self.monedaComputable(): self.importeComputable()}

    def claveComponente(self):
        return f"registro:{self.rubro_dashboard}:{self.pk}"

    # --- Operaciones que define cada hoja ---

    def importeComputable(self):
        raise NotImplementedError

    def periodoComputable(self):
        raise NotImplementedError

    def monedaComputable(self):
        return "ARS"

    def componenteComputable(self):
        """(clave, nombre) del componente del rubro, o None si cuelga directo del rubro."""
        return None

    def movimiento(self):
        """Fila del detalle de movimientos (CU-003-007)."""
        raise NotImplementedError

    def comprobantes(self):
        """Documentación adjunta (CU-003-007-001)."""
        return []


# =========================================================
# COMPUESTO
# =========================================================

class GrupoImportes(ComponenteImporte):
    """
    Agrupa componentes (grupos o registros) y responde la misma interfaz.
    Vive solo en memoria durante la consulta: no posee ni modifica los
    registros (agregación, no composición). Los hijos no guardan referencia
    a su grupo; el árbol se recorre de arriba hacia abajo.
    """

    def __init__(self, clave, nombre):
        self.clave = clave
        self.nombre = nombre
        self.hijos = []
        self._subgrupos = {}

    def agregar(self, componente):
        self.hijos.append(componente)

        if isinstance(componente, GrupoImportes):
            self._subgrupos[componente.clave] = componente

        return componente

    def obtenerHijos(self):
        return list(self.hijos)

    def importePorMoneda(self):
        return sumar_por_moneda(hijo.importePorMoneda() for hijo in self.hijos)

    def descripcion(self):
        return self.nombre

    def claveComponente(self):
        return self.clave

    # --- Ayudas para armar el árbol (no forman parte de la interfaz) ---

    def subgrupo(self, clave, nombre):
        """Devuelve el subgrupo con esa clave, creándolo si todavía no existe."""
        if clave not in self._subgrupos:
            self.agregar(GrupoImportes(clave, nombre))

        return self._subgrupos[clave]

    def buscar(self, clave):
        return self._subgrupos.get(clave)

    def registros(self):
        """Todas las hojas del grupo, a cualquier profundidad."""
        for hijo in self.hijos:
            if isinstance(hijo, GrupoImportes):
                yield from hijo.registros()
            else:
                yield hijo
