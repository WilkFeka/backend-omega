"""
CU-003: servicios del dashboard histórico.

    ConsultarHistoricos  -> obtiene las hojas de los cuatro rubros con los filtros activos
    AgruparPorPeriodo    -> arma el árbol  período → rubro → componente → registros   (Cliente)
    CompararPeriodos     -> KPI de variación (CU-003-005)                             (Cliente)
    DesglosarVariacion   -> diferencias por componente (CU-003-005-001)               (Cliente)

Los tres clientes solo usan la interfaz ComponenteImporte: le piden
importePorMoneda() a un grupo o a un registro sin saber cuál de los dos es.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Q

from Employees.models import Employee
from Expenses.models import Expense
from Loans.models import Loan
from Salaries.models import Salary
from VatRefunds.models import VatRefundDetail

from .composite import CERO, GrupoImportes, sumar_por_moneda


# =========================================================
# FILTROS (CU-003-006)
# =========================================================

@dataclass
class FiltrosDashboard:
    empleado: int | None = None
    grupo: int | None = None
    cargo: int | None = None
    desde: date | None = None
    hasta: date | None = None

    @property
    def por_empleado(self):
        """¿Hay algún criterio por empleado, grupo o cargo?"""
        return any(valor is not None for valor in (self.empleado, self.grupo, self.cargo))

    def empleados(self):
        """Empleados que cumplen todos los criterios a la vez (paso 4)."""
        queryset = Employee.objects.all()

        if self.empleado is not None:
            queryset = queryset.filter(id=self.empleado)
        if self.grupo is not None:
            queryset = queryset.filter(group_id=self.grupo)
        if self.cargo is not None:
            queryset = queryset.filter(position_id=self.cargo)

        return queryset

    def to_dict(self):
        return {
            "empleado": self.empleado,
            "grupo": self.grupo,
            "cargo": self.cargo,
            "desde": self.desde.strftime("%Y-%m") if self.desde else None,
            "hasta": self.hasta.strftime("%Y-%m") if self.hasta else None,
        }

    @classmethod
    def desde_parametros(cls, params):
        def entero(clave):
            valor = params.get(clave)

            if valor in (None, "", "null"):
                return None

            if not str(valor).isdigit():
                raise ValueError(f"El filtro «{clave}» es inválido.")

            return int(valor)

        def periodo(clave):
            valor = params.get(clave)

            if not valor:
                return None

            try:
                anio, mes = str(valor).split("-")[:2]
                return date(int(anio), int(mes), 1)
            except (TypeError, ValueError):
                raise ValueError(f"El período «{clave}» debe tener formato AAAA-MM.")

        filtros = cls(
            empleado=entero("empleado"),
            grupo=entero("grupo"),
            cargo=entero("cargo"),
            desde=periodo("desde"),
            hasta=periodo("hasta"),
        )

        if filtros.desde and filtros.hasta and filtros.desde > filtros.hasta:
            raise ValueError("El período «desde» no puede ser posterior a «hasta».")

        return filtros


# =========================================================
# RUBROS
# =========================================================

def _rango(queryset, campo, filtros):
    if filtros.desde:
        queryset = queryset.filter(**{f"{campo}__gte": filtros.desde})

    if filtros.hasta:
        anio, mes = (filtros.hasta.year + 1, 1) if filtros.hasta.month == 12 else (filtros.hasta.year, filtros.hasta.month + 1)
        queryset = queryset.filter(**{f"{campo}__lt": date(anio, mes, 1)})

    return queryset


def consultar_sueldos(filtros, empleados):
    queryset = Salary.objects.filter(anulado=False).select_related("employee").prefetch_related(
        "discounts", "additionals", "documents"
    )

    if empleados is not None:
        queryset = queryset.filter(employee__in=empleados)

    return _rango(queryset, "periodo", filtros)


def consultar_reintegros(filtros, empleados):
    queryset = VatRefundDetail.objects.select_related("beneficiary")

    if empleados is not None:
        queryset = queryset.filter(beneficiary__employee__in=empleados)

    return _rango(queryset, "period", filtros)


def consultar_prestamos(filtros, empleados):
    queryset = Loan.objects.exclude(status=Loan.Status.CANCELLED).select_related("employee")

    if empleados is not None:
        queryset = queryset.filter(employee__in=empleados)

    return _rango(queryset, "delivery_date", filtros)


def consultar_gastos(filtros, empleados):
    queryset = Expense.objects.filter(amount__isnull=False).select_related("employee").prefetch_related("attachments")

    if empleados is not None:
        queryset = queryset.filter(employee__in=empleados)

    return _rango(queryset, "period", filtros)


@dataclass(frozen=True)
class Rubro:
    clave: str
    nombre: str
    consultar: object
    componente: str  # cómo se llaman los componentes del rubro en el desglose


# Sumar un rubro nuevo es agregar una entrada acá y una hoja nueva:
# los clientes del Composite no cambian.
RUBROS = [
    Rubro("sueldos", "Sueldos", consultar_sueldos, "Empleado"),
    Rubro("reintegros", "Reintegros de IVA", consultar_reintegros, "Beneficiario"),
    Rubro("prestamos", "Préstamos", consultar_prestamos, "Persona"),
    Rubro("gastos", "Gastos", consultar_gastos, "Categoría"),
]

RUBROS_POR_CLAVE = {rubro.clave: rubro for rubro in RUBROS}


@dataclass
class ResultadoConsulta:
    registros: list = field(default_factory=list)
    errores: dict = field(default_factory=dict)       # rubro -> mensaje (flujo 2b)
    sin_coincidencias: bool = False                    # flujo 4a de CU-003-006


class ConsultarHistoricos:
    """Obtiene las hojas de cada rubro. Un rubro que falla no impide mostrar los demás."""

    def ejecutar(self, filtros, rubros=None):
        resultado = ResultadoConsulta()
        empleados = None

        if filtros.por_empleado:
            empleados = list(filtros.empleados().values_list("id", flat=True))

            if not empleados:
                resultado.sin_coincidencias = True
                return resultado

        for rubro in rubros or RUBROS:
            try:
                resultado.registros.extend(rubro.consultar(filtros, empleados))
            except Exception:
                resultado.errores[rubro.clave] = f"No se pudo cargar la información de {rubro.nombre.lower()}."

        return resultado


# =========================================================
# CLIENTE: AgruparPorPeriodo
# =========================================================

class ArbolHistorico:
    """Raíz del árbol: un GrupoImportes por período."""

    def __init__(self):
        self.periodos = {}

    def periodo(self, periodo):
        if periodo not in self.periodos:
            self.periodos[periodo] = GrupoImportes(periodo.strftime("%Y-%m"), periodo.strftime("%m/%Y"))

        return self.periodos[periodo]

    def rubro(self, periodo, clave_rubro):
        """Grupo del rubro en el período. Si no hay registros, un grupo vacío (importe {})."""
        grupo = self.periodos.get(periodo)
        encontrado = grupo.buscar(clave_rubro) if grupo else None
        return encontrado or GrupoImportes(clave_rubro, RUBROS_POR_CLAVE[clave_rubro].nombre)

    def periodos_ordenados(self):
        return sorted(self.periodos)


class AgruparPorPeriodo:

    def armar(self, registros):
        arbol = ArbolHistorico()

        for registro in registros:
            rubro = RUBROS_POR_CLAVE[registro.rubro_dashboard]
            grupo_rubro = arbol.periodo(registro.periodoComputable()).subgrupo(rubro.clave, rubro.nombre)
            componente = registro.componenteComputable()

            if componente is None:
                # Sin componente: cuelga directo del rubro, al lado de los grupos.
                grupo_rubro.agregar(registro)
            else:
                clave, nombre = componente
                grupo_rubro.subgrupo(clave, nombre).agregar(registro)

        return arbol


# =========================================================
# CLIENTE: CompararPeriodos (CU-003-005)
# =========================================================

def _porcentaje(diferencia, anterior):
    if not anterior:
        return None  # flujo 5a: no se puede calcular

    return (diferencia / anterior * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class CompararPeriodos:

    def comparar(self, actual, anterior):
        """Recibe dos ComponenteImporte (grupos o registros) y devuelve la variación por moneda."""
        importes_actual = actual.importePorMoneda()
        importes_anterior = anterior.importePorMoneda()
        variaciones = {}

        for moneda in sorted(set(importes_actual) | set(importes_anterior)):
            valor_actual = importes_actual.get(moneda, CERO)
            valor_anterior = importes_anterior.get(moneda, CERO)
            diferencia = valor_actual - valor_anterior

            variaciones[moneda] = {
                "actual": valor_actual,
                "anterior": valor_anterior,
                "diferencia": diferencia,
                "porcentaje": _porcentaje(diferencia, valor_anterior),
            }

        return variaciones


# =========================================================
# CLIENTE: DesglosarVariacion (CU-003-005-001)
# =========================================================

class DesglosarVariacion:

    def __init__(self, comparador=None):
        self.comparador = comparador or CompararPeriodos()

    def desglosar(self, grupo_actual, grupo_anterior):
        """
        Recorre los hijos del rubro en ambos períodos y los empareja por
        clave. Un componente que falta en un período vale {} (cero, flujo 4a).
        """
        actuales = {hijo.claveComponente(): hijo for hijo in grupo_actual.obtenerHijos()}
        anteriores = {hijo.claveComponente(): hijo for hijo in grupo_anterior.obtenerHijos()}
        vacio = GrupoImportes("", "")
        componentes = []

        for clave in list(actuales) + [clave for clave in anteriores if clave not in actuales]:
            hijo = actuales.get(clave) or anteriores.get(clave)
            componentes.append({
                "clave": clave,
                "descripcion": hijo.descripcion(),
                "variaciones": self.comparador.comparar(actuales.get(clave, vacio), anteriores.get(clave, vacio)),
            })

        total = self.comparador.comparar(grupo_actual, grupo_anterior)

        # Restricción del patrón: la variación total coincide con la suma de las partes.
        suma = sumar_por_moneda(
            {moneda: valores["diferencia"] for moneda, valores in item["variaciones"].items()}
            for item in componentes
        )
        assert all(suma.get(moneda, CERO) == valores["diferencia"] for moneda, valores in total.items())

        componentes.sort(
            key=lambda item: -max((abs(v["diferencia"]) for v in item["variaciones"].values()), default=CERO)
        )

        return componentes, total


# =========================================================
# ARMADO DE LA RESPUESTA DEL DASHBOARD
# =========================================================

def meses_entre(inicio, fin):
    actual = inicio

    while actual <= fin:
        yield actual
        actual = date(actual.year + (actual.month // 12), actual.month % 12 + 1, 1)


def mes_anterior(periodo):
    return date(periodo.year - 1, 12, 1) if periodo.month == 1 else date(periodo.year, periodo.month - 1, 1)


def construir_dashboard(filtros):
    consulta = ConsultarHistoricos().ejecutar(filtros)
    arbol = AgruparPorPeriodo().armar(consulta.registros)
    comparador = CompararPeriodos()

    existentes = arbol.periodos_ordenados()

    # Los registros ya vienen acotados por el rango, así que la serie va del
    # primer al último período (o al rango pedido), sin huecos.
    if existentes:
        periodos = list(meses_entre(filtros.desde or existentes[0], filtros.hasta or existentes[-1]))
    else:
        periodos = []

    rubros = []

    for rubro in RUBROS:
        serie = [
            {"periodo": periodo.strftime("%Y-%m"), "importes": arbol.rubro(periodo, rubro.clave).importePorMoneda()}
            for periodo in periodos
        ]
        con_datos = [periodo for periodo in periodos if arbol.rubro(periodo, rubro.clave).obtenerHijos()]
        monedas = sorted({moneda for punto in serie for moneda in punto["importes"]})

        kpi = None

        if con_datos:
            ultimo = con_datos[-1]
            anterior = mes_anterior(ultimo)

            if periodos and anterior >= periodos[0]:
                kpi = {
                    "periodo": ultimo.strftime("%Y-%m"),
                    "anterior": anterior.strftime("%Y-%m"),
                    "variaciones": comparador.comparar(
                        arbol.rubro(ultimo, rubro.clave), arbol.rubro(anterior, rubro.clave)
                    ),
                }
            else:
                kpi = {"periodo": ultimo.strftime("%Y-%m"), "anterior": None, "variaciones": None}

        rubros.append({
            "clave": rubro.clave,
            "nombre": rubro.nombre,
            "componente": rubro.componente,
            "error": consulta.errores.get(rubro.clave),
            "con_datos": bool(con_datos),
            "monedas": monedas,
            "serie": serie,
            "total": sumar_por_moneda(punto["importes"] for punto in serie),
            "kpi": kpi,
        })

    return {
        "filtros": filtros.to_dict(),
        "sin_coincidencias": consulta.sin_coincidencias,
        "periodos": [periodo.strftime("%Y-%m") for periodo in periodos],
        "rubros": rubros,
    }, arbol


def registros_del_rubro(filtros, clave_rubro, periodo):
    """Hojas que componen el total de un rubro en un período (CU-003-007)."""
    rubro = RUBROS_POR_CLAVE[clave_rubro]
    acotados = FiltrosDashboard(
        empleado=filtros.empleado, grupo=filtros.grupo, cargo=filtros.cargo, desde=periodo, hasta=periodo
    )
    consulta = ConsultarHistoricos().ejecutar(acotados, rubros=[rubro])

    if consulta.errores:
        raise RuntimeError(consulta.errores[clave_rubro])

    return AgruparPorPeriodo().armar(consulta.registros).rubro(periodo, clave_rubro)


def desglose(filtros, clave_rubro, periodo, anterior):
    actual = registros_del_rubro(filtros, clave_rubro, periodo)
    previo = registros_del_rubro(filtros, clave_rubro, anterior)
    return DesglosarVariacion().desglosar(actual, previo)
