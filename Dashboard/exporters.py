"""
CU-003-008 Exportar informe del dashboard (PDF o XLSX), sin dependencias nuevas.
"""

import io
import zipfile

from datetime import datetime
from decimal import Decimal
from xml.sax.saxutils import escape


def formato_importe(valor, moneda="ARS"):
    numero = Decimal(valor or 0).quantize(Decimal("0.01"))
    entero, decimales = f"{abs(numero):,.2f}".split(".")
    signo = "-" if numero < 0 else ""
    simbolo = "US$" if moneda == "USD" else "$"
    return f"{signo}{simbolo} {entero.replace(',', '.')},{decimales}"


def formato_periodo(periodo):
    anio, mes = periodo.split("-")
    return f"{mes}/{anio}"


def texto_variacion(kpi, moneda):
    if not kpi or not kpi.get("variaciones"):
        return "Comparación no disponible"

    datos = kpi["variaciones"].get(moneda)

    if not datos:
        return "Comparación no disponible"

    diferencia = Decimal(datos["diferencia"])
    signo = "+" if diferencia > 0 else ""
    porcentaje = "% no calculable" if datos["porcentaje"] is None else f"{signo}{Decimal(datos['porcentaje']):.2f} %".replace(".", ",")
    return (
        f"{formato_periodo(kpi['periodo'])} vs {formato_periodo(kpi['anterior'])}: "
        f"{signo}{formato_importe(diferencia, moneda)} ({porcentaje})"
    )


# =========================================================
# XLSX
# =========================================================

def _columna(indice):
    letras = ""
    indice += 1

    while indice:
        indice, resto = divmod(indice - 1, 26)
        letras = chr(65 + resto) + letras

    return letras


ESTILOS_XLSX = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<numFmts count="2"><numFmt numFmtId="164" formatCode="#,##0.00"/>'
    '<numFmt numFmtId="165" formatCode="0.00&quot; %&quot;"/></numFmts>'
    '<fonts count="4"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="14"/><color rgb="FF7E22CE"/><name val="Calibri"/></font>'
    '<font><sz val="10"/><color rgb="FF71717A"/><name val="Calibri"/></font></fonts>'
    '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FFF3E8FF"/></patternFill></fill></fills>'
    '<borders count="1"><border/></borders>'
    '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
    '<cellXfs count="6"><xf/>'
    '<xf fontId="1" fillId="2" applyFont="1" applyFill="1"/>'
    '<xf numFmtId="164" applyNumberFormat="1"/>'
    '<xf fontId="2" applyFont="1"/>'
    '<xf fontId="3" applyFont="1"/>'
    '<xf numFmtId="165" applyNumberFormat="1"/>'
    "</cellXfs></styleSheet>"
)

# Estilos: 0 normal, 1 encabezado, 2 importe, 3 título, 4 nota, 5 porcentaje
NORMAL, ENCABEZADO, IMPORTE, TITULO, NOTA, PORCENTAJE = range(6)


def _hoja_xml(filas, anchos):
    filas_xml = []

    for numero, fila in enumerate(filas, start=1):
        celdas = []

        for indice, celda in enumerate(fila):
            if celda is None:
                continue

            valor, estilo = celda if isinstance(celda, tuple) else (celda, NORMAL)
            ref = f"{_columna(indice)}{numero}"

            if isinstance(valor, (int, float, Decimal)) and not isinstance(valor, bool):
                celdas.append(f'<c r="{ref}" s="{estilo}"><v>{valor}</v></c>')
            else:
                texto = escape(str(valor))
                celdas.append(f'<c r="{ref}" t="inlineStr" s="{estilo}"><is><t xml:space="preserve">{texto}</t></is></c>')

        filas_xml.append(f'<row r="{numero}">{"".join(celdas)}</row>')

    columnas = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{ancho}" customWidth="1"/>' for i, ancho in enumerate(anchos)
    )

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<cols>{columnas}</cols><sheetData>{''.join(filas_xml)}</sheetData></worksheet>"
    )


def libro_xlsx(hojas):
    """hojas: lista de (nombre, filas, anchos)."""
    tipos = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(hojas) + 1)
    )
    relaciones = "".join(
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(hojas) + 1)
    )
    hojas_libro = "".join(
        f'<sheet name="{escape(nombre)}" sheetId="{i}" r:id="rId{i}"/>' for i, (nombre, _, _) in enumerate(hojas, start=1)
    )

    archivos = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            f"{tipos}</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        ),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{hojas_libro}</sheets></workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{relaciones}"
            f'<Relationship Id="rId{len(hojas) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>"
        ),
        "xl/styles.xml": ESTILOS_XLSX,
    }

    for i, (_, filas, anchos) in enumerate(hojas, start=1):
        archivos[f"xl/worksheets/sheet{i}.xml"] = _hoja_xml(filas, anchos)

    salida = io.BytesIO()

    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for nombre, contenido in archivos.items():
            zip_file.writestr(nombre, contenido)

    return salida.getvalue()


def exportar_xlsx(informe, encabezado):
    columnas = [(rubro, moneda) for rubro in informe["rubros"] for moneda in (rubro["monedas"] or ["ARS"])]

    historico = [[("Informe del dashboard histórico", TITULO)]]
    historico += [[(linea, NOTA)] for linea in encabezado]
    historico.append([])
    historico.append([("Período", ENCABEZADO)] + [(f"{r['nombre']} ({m})", ENCABEZADO) for r, m in columnas])

    for indice, periodo in enumerate(informe["periodos"]):
        fila = [formato_periodo(periodo)]

        for rubro, moneda in columnas:
            fila.append((Decimal(rubro["serie"][indice]["importes"].get(moneda, 0)), IMPORTE))

        historico.append(fila)

    historico.append(
        [("Total", ENCABEZADO)] + [(Decimal(r["total"].get(m, 0)), IMPORTE) for r, m in columnas]
    )

    variaciones = [[("Variación entre períodos (KPI)", TITULO)], []]
    variaciones.append([(titulo, ENCABEZADO) for titulo in (
        "Rubro", "Moneda", "Período", "Comparado con", "Importe", "Importe anterior", "Diferencia", "Variación %"
    )])

    for rubro in informe["rubros"]:
        kpi = rubro["kpi"]

        if not rubro["con_datos"]:
            variaciones.append([rubro["nombre"], "", "Sin datos para los filtros activos"])
        elif not kpi or not kpi["variaciones"]:
            variaciones.append([rubro["nombre"], "", formato_periodo(kpi["periodo"]), "Comparación no disponible"])
        else:
            for moneda, datos in kpi["variaciones"].items():
                variaciones.append([
                    rubro["nombre"],
                    moneda,
                    formato_periodo(kpi["periodo"]),
                    formato_periodo(kpi["anterior"]),
                    (Decimal(datos["actual"]), IMPORTE),
                    (Decimal(datos["anterior"]), IMPORTE),
                    (Decimal(datos["diferencia"]), IMPORTE),
                    (Decimal(datos["porcentaje"]), PORCENTAJE) if datos["porcentaje"] is not None else "No calculable",
                ])

    return libro_xlsx([
        ("Histórico", historico, [14] + [22] * len(columnas)),
        ("Variaciones", variaciones, [22, 10, 12, 16, 18, 18, 18, 14]),
    ])


# =========================================================
# PDF
# =========================================================

ANCHO, ALTO = 595, 842  # A4 vertical
MARGEN = 40
VIOLETA = "0.596 0.063 0.835"
GRIS = "0.443 0.443 0.478"
NEGRO = "0.094 0.094 0.106"
BORDE = "0.894 0.894 0.906"


def _pdf_texto(texto):
    seguro = str(texto).encode("cp1252", errors="replace").decode("latin-1")
    return seguro.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _ancho_texto(texto, tamanio):
    return len(str(texto)) * tamanio * 0.5


class DocumentoPDF:

    def __init__(self):
        self.paginas = []
        self.nueva_pagina()

    def nueva_pagina(self):
        self.comandos = []
        self.paginas.append(self.comandos)
        self.y = ALTO - MARGEN

    def texto(self, x, y, texto, tamanio=9, color=NEGRO, negrita=False, derecha=False):
        if derecha:
            x -= _ancho_texto(texto, tamanio)

        fuente = "/F2" if negrita else "/F1"
        self.comandos.append(f"{color} rg BT {fuente} {tamanio} Tf {x:.1f} {y:.1f} Td ({_pdf_texto(texto)}) Tj ET")

    def rect(self, x, y, ancho, alto, color):
        self.comandos.append(f"{color} rg {x:.1f} {y:.1f} {ancho:.1f} {alto:.1f} re f")

    def linea(self, x1, y1, x2, y2, color=BORDE, grosor=0.6):
        self.comandos.append(f"{color} RG {grosor} w {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S")

    def espacio(self, alto):
        if self.y - alto < MARGEN + 20:
            self.nueva_pagina()

    def bytes(self):
        generado = datetime.now().strftime("%d/%m/%Y %H:%M")

        for numero, pagina in enumerate(self.paginas, start=1):
            pagina.append(
                f"{GRIS} rg BT /F1 8 Tf {MARGEN} 22 Td "
                f"({_pdf_texto(f'Omega SM - generado el {generado} - página {numero} de {len(self.paginas)}')}) Tj ET"
            )

        objetos = [None, None,
                   b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
                   b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"]
        ids = []

        for pagina in self.paginas:
            flujo = "\n".join(pagina).encode("latin-1")
            objetos.append(b"<< /Length %d >>\nstream\n" % len(flujo) + flujo + b"\nendstream")
            contenido = len(objetos)
            objetos.append(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {ANCHO} {ALTO}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {contenido} 0 R >>".encode()
            )
            ids.append(len(objetos))

        objetos[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
        objetos[1] = f"<< /Type /Pages /Kids [{' '.join(f'{i} 0 R' for i in ids)}] /Count {len(ids)} >>".encode()

        salida = io.BytesIO()
        salida.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        posiciones = []

        for numero, contenido in enumerate(objetos, start=1):
            posiciones.append(salida.tell())
            salida.write(f"{numero} 0 obj\n".encode() + contenido + b"\nendobj\n")

        xref = salida.tell()
        salida.write(f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode())

        for posicion in posiciones:
            salida.write(f"{posicion:010d} 00000 n \n".encode())

        salida.write(f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
        return salida.getvalue()


def _grafico_barras(pdf, rubro, periodos, moneda):
    alto, ancho = 120, ANCHO - 2 * MARGEN
    pdf.espacio(alto + 40)
    base = pdf.y - alto
    valores = [Decimal(punto["importes"].get(moneda, 0)) for punto in rubro["serie"]]
    maximo = max(valores, default=Decimal(0)) or Decimal(1)

    pdf.texto(MARGEN, pdf.y + 2, formato_importe(maximo, moneda), 7, GRIS)
    pdf.linea(MARGEN, base, MARGEN + ancho, base, GRIS, 0.8)

    paso = ancho / max(len(periodos), 1)
    barra = min(paso * 0.6, 28)
    cada = max(1, round(len(periodos) / 12))

    for indice, (periodo, valor) in enumerate(zip(periodos, valores)):
        x = MARGEN + paso * indice + (paso - barra) / 2
        altura = float(valor / maximo) * (alto - 14)

        if altura > 0:
            pdf.rect(x, base, barra, max(altura, 1), VIOLETA)

        if indice % cada == 0 or indice == len(periodos) - 1:
            etiqueta = formato_periodo(periodo)
            pdf.texto(x + barra / 2 - _ancho_texto(etiqueta, 6.5) / 2, base - 10, etiqueta, 6.5, GRIS)

    pdf.y = base - 26


def exportar_pdf(informe, encabezado):
    pdf = DocumentoPDF()
    pdf.texto(MARGEN, pdf.y - 16, "Informe del dashboard histórico", 18, VIOLETA, negrita=True)
    pdf.y -= 34

    for linea in encabezado:
        pdf.texto(MARGEN, pdf.y, linea, 9, GRIS)
        pdf.y -= 13

    pdf.y -= 8

    # --- Resumen de KPI ---
    pdf.rect(MARGEN, pdf.y - 6, ANCHO - 2 * MARGEN, 18, "0.953 0.910 1")
    pdf.texto(MARGEN + 6, pdf.y, "Rubro", 8.5, negrita=True)
    pdf.texto(MARGEN + 150, pdf.y, "Total del rango", 8.5, negrita=True)
    pdf.texto(MARGEN + 270, pdf.y, "Variación del último período", 8.5, negrita=True)
    pdf.y -= 20

    for rubro in informe["rubros"]:
        monedas = rubro["monedas"] or ["ARS"]

        for moneda in monedas:
            pdf.texto(MARGEN + 6, pdf.y, f"{rubro['nombre']}" + (f" ({moneda})" if len(monedas) > 1 else ""), 8.5)

            if rubro["error"]:
                pdf.texto(MARGEN + 150, pdf.y, rubro["error"], 8.5, GRIS)
            elif not rubro["con_datos"]:
                pdf.texto(MARGEN + 150, pdf.y, "Sin datos para los filtros activos", 8.5, GRIS)
            else:
                pdf.texto(MARGEN + 150, pdf.y, formato_importe(rubro["total"].get(moneda, 0), moneda), 8.5)
                pdf.texto(MARGEN + 270, pdf.y, texto_variacion(rubro["kpi"], moneda), 8.5)

            pdf.linea(MARGEN, pdf.y - 6, ANCHO - MARGEN, pdf.y - 6)
            pdf.y -= 18

    # --- Un apartado por rubro: gráfico + totales por período ---
    for rubro in informe["rubros"]:
        if not rubro["con_datos"]:
            continue

        for moneda in rubro["monedas"]:
            pdf.espacio(220)
            pdf.y -= 14
            titulo = rubro["nombre"] + (f" ({moneda})" if len(rubro["monedas"]) > 1 else "")
            pdf.texto(MARGEN, pdf.y, titulo, 12, NEGRO, negrita=True)
            pdf.texto(ANCHO - MARGEN, pdf.y, texto_variacion(rubro["kpi"], moneda), 8.5, GRIS, derecha=True)
            pdf.y -= 26
            _grafico_barras(pdf, rubro, informe["periodos"], moneda)

            columnas = 3
            ancho_columna = (ANCHO - 2 * MARGEN) / columnas
            filas = [
                (formato_periodo(punto["periodo"]), formato_importe(punto["importes"].get(moneda, 0), moneda))
                for punto in rubro["serie"]
            ]
            por_columna = -(-len(filas) // columnas)

            for fila_indice in range(por_columna):
                pdf.espacio(14)

                for columna in range(columnas):
                    indice = columna * por_columna + fila_indice

                    if indice < len(filas):
                        x = MARGEN + columna * ancho_columna
                        pdf.texto(x, pdf.y, filas[indice][0], 8, GRIS)
                        pdf.texto(x + ancho_columna - 12, pdf.y, filas[indice][1], 8, derecha=True)

                pdf.y -= 13

    return pdf.bytes()
