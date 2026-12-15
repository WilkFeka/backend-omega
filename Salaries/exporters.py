"""
CU-002-010 Exportar resumen de liquidaciones (PDF o XLSX).

Se generan con la librería estándar (zipfile + XML para XLSX, PDF 1.4 con
la fuente Helvetica incluida en todos los lectores), sin dependencias nuevas.
"""

import io
import zipfile

from datetime import datetime
from decimal import Decimal
from xml.sax.saxutils import escape


COLUMNAS = [
    # clave, título, ancho PDF, es importe
    ("empleado", "Empleado", 150, False),
    ("gremio", "Gremio", 70, False),
    ("grupo", "Grupo", 70, False),
    ("estado", "Estado", 58, False),
    ("transferencia_estado", "Transf.", 46, False),
    ("importe_recibo", "Recibo", 64, True),
    ("total_descuentos", "Descuentos", 60, True),
    ("total_adicionales", "Adicionales", 60, True),
    ("ajuste_efectivo", "Efectivo", 56, True),
    ("importe_final", "Importe final", 68, True),
    ("total_embargos", "Embargos", 56, True),
]


def formato_importe(valor):
    numero = Decimal(valor or 0).quantize(Decimal("0.01"))
    entero, decimales = f"{numero:,.2f}".split(".")
    return f"$ {entero.replace(',', '.')},{decimales}"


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


def exportar_xlsx(titulo, filas, totales):
    def celda(ref, valor, estilo=0, numero=False):
        if numero:
            return f'<c r="{ref}" s="{estilo or 2}"><v>{Decimal(valor or 0)}</v></c>'

        texto = escape(str(valor if valor is not None else ""))
        return f'<c r="{ref}" t="inlineStr" s="{estilo}"><is><t xml:space="preserve">{texto}</t></is></c>'

    filas_xml = [f'<row r="1">{celda("A1", titulo, 3)}</row>']
    filas_xml.append(
        '<row r="3">'
        + "".join(celda(f"{_columna(i)}3", nombre, 1) for i, (_, nombre, _, _) in enumerate(COLUMNAS))
        + "</row>"
    )

    numero_fila = 3

    for fila in filas:
        numero_fila += 1
        filas_xml.append(
            f'<row r="{numero_fila}">'
            + "".join(
                celda(f"{_columna(i)}{numero_fila}", fila.get(clave), numero=es_importe)
                for i, (clave, _, _, es_importe) in enumerate(COLUMNAS)
            )
            + "</row>"
        )

    numero_fila += 1
    filas_xml.append(
        f'<row r="{numero_fila}">'
        + "".join(
            celda(f"{_columna(i)}{numero_fila}", totales.get(clave, "Totales" if i == 0 else ""), 4 if es_importe else 1, numero=es_importe and clave in totales)
            for i, (clave, _, _, es_importe) in enumerate(COLUMNAS)
        )
        + "</row>"
    )

    anchos = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{max(12, ancho // 5)}" customWidth="1"/>'
        for i, (_, _, ancho, _) in enumerate(COLUMNAS)
    )

    hoja = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="3" topLeftCell="A4" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f"<cols>{anchos}</cols><sheetData>{''.join(filas_xml)}</sheetData></worksheet>"
    )

    estilos = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="1"><numFmt numFmtId="164" formatCode="&quot;$&quot; #,##0.00"/></numFmts>'
        '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="14"/><color rgb="FF7E22CE"/><name val="Calibri"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFF3E8FF"/></patternFill></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
        '<cellXfs count="5"><xf/>'
        '<xf fontId="1" fillId="2" applyFont="1" applyFill="1"/>'
        '<xf numFmtId="164" applyNumberFormat="1"/>'
        '<xf fontId="2" applyFont="1"/>'
        '<xf numFmtId="164" fontId="1" fillId="2" applyNumberFormat="1" applyFont="1" applyFill="1"/>'
        "</cellXfs></styleSheet>"
    )

    archivos = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            "</Types>"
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
            '<sheets><sheet name="Liquidaciones" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>"
        ),
        "xl/worksheets/sheet1.xml": hoja,
        "xl/styles.xml": estilos,
    }

    salida = io.BytesIO()

    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for nombre, contenido in archivos.items():
            zip_file.writestr(nombre, contenido)

    return salida.getvalue()


# =========================================================
# PDF
# =========================================================

ANCHO_PAGINA, ALTO_PAGINA = 842, 595  # A4 apaisado
MARGEN = 28
ALTO_FILA = 18
LETRA_HELVETICA = 0.5  # ancho medio aproximado de un carácter, en proporción al tamaño


def _texto_pdf(texto):
    seguro = str(texto).encode("cp1252", errors="replace").decode("latin-1")
    return seguro.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _recortar(texto, ancho, tamanio):
    texto = str(texto or "")
    maximo = int(ancho / (tamanio * LETRA_HELVETICA))

    return texto if len(texto) <= maximo else texto[: max(maximo - 1, 1)] + "…"


def exportar_pdf(titulo, subtitulo, filas, totales):
    paginas = []
    comandos = []
    y = 0

    def nueva_pagina():
        nonlocal comandos, y
        comandos = []
        paginas.append(comandos)
        y = ALTO_PAGINA - MARGEN

        comandos.append(f"0.494 0.133 0.808 rg BT /F2 16 Tf {MARGEN} {y - 14} Td ({_texto_pdf(titulo)}) Tj ET")
        comandos.append(f"0.443 0.443 0.478 rg BT /F1 9 Tf {MARGEN} {y - 30} Td ({_texto_pdf(subtitulo)}) Tj ET")
        y -= 50
        fila_pdf({nombre: nombre for _, nombre, _, _ in COLUMNAS}, encabezado=True)

    def fila_pdf(valores, encabezado=False, total=False):
        nonlocal y

        if encabezado or total:
            comandos.append(f"0.953 0.910 1 rg {MARGEN} {y - ALTO_FILA + 4} {ANCHO_PAGINA - 2 * MARGEN} {ALTO_FILA} re f")
        else:
            comandos.append(f"0.894 0.894 0.906 RG 0.5 w {MARGEN} {y - ALTO_FILA + 4} m {ANCHO_PAGINA - MARGEN} {y - ALTO_FILA + 4} l S")

        fuente = "/F2" if encabezado or total else "/F1"
        x = MARGEN + 4

        for clave, nombre, ancho, es_importe in COLUMNAS:
            if encabezado:
                texto = nombre
            elif es_importe:
                texto = formato_importe(valores[clave]) if clave in valores else ""
            else:
                texto = valores.get(clave, "")

            texto = _recortar(texto, ancho - 6, 8)
            posicion = x + ancho - 8 - len(texto) * 8 * LETRA_HELVETICA if es_importe else x
            comandos.append(f"0.094 0.094 0.106 rg BT {fuente} 8 Tf {posicion:.1f} {y - 9} Td ({_texto_pdf(texto)}) Tj ET")
            x += ancho

        y -= ALTO_FILA

    nueva_pagina()

    for fila in filas:
        if y < MARGEN + 2 * ALTO_FILA:
            nueva_pagina()

        fila_pdf(fila)

    if y < MARGEN + ALTO_FILA:
        nueva_pagina()

    fila_pdf({"empleado": f"Totales ({len(filas)} liquidaciones)", **totales}, total=True)

    generado = datetime.now().strftime("%d/%m/%Y %H:%M")

    for numero, pagina in enumerate(paginas, start=1):
        pie = f"Omega SM - generado el {generado} - página {numero} de {len(paginas)}"
        pagina.append(f"0.443 0.443 0.478 rg BT /F1 8 Tf {MARGEN} 16 Td ({_texto_pdf(pie)}) Tj ET")

    objetos = []

    def agregar(contenido):
        objetos.append(contenido)
        return len(objetos)

    catalogo = agregar(None)
    raiz_paginas = agregar(None)
    fuente_normal = agregar(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    fuente_negrita = agregar(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")

    ids_paginas = []

    for pagina in paginas:
        flujo = "\n".join(pagina).encode("latin-1")
        contenido = agregar(b"<< /Length %d >>\nstream\n" % len(flujo) + flujo + b"\nendstream")
        ids_paginas.append(agregar(
            (
                f"<< /Type /Page /Parent {raiz_paginas} 0 R /MediaBox [0 0 {ANCHO_PAGINA} {ALTO_PAGINA}] "
                f"/Resources << /Font << /F1 {fuente_normal} 0 R /F2 {fuente_negrita} 0 R >> >> "
                f"/Contents {contenido} 0 R >>"
            ).encode()
        ))

    objetos[catalogo - 1] = f"<< /Type /Catalog /Pages {raiz_paginas} 0 R >>".encode()
    objetos[raiz_paginas - 1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{i} 0 R' for i in ids_paginas)}] /Count {len(ids_paginas)} >>"
    ).encode()

    salida = io.BytesIO()
    salida.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    posiciones = []

    for numero, contenido in enumerate(objetos, start=1):
        posiciones.append(salida.tell())
        salida.write(f"{numero} 0 obj\n".encode() + contenido + b"\nendobj\n")

    inicio_xref = salida.tell()
    salida.write(f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode())

    for posicion in posiciones:
        salida.write(f"{posicion:010d} 00000 n \n".encode())

    salida.write(
        f"trailer\n<< /Size {len(objetos) + 1} /Root {catalogo} 0 R >>\nstartxref\n{inicio_xref}\n%%EOF".encode()
    )

    return salida.getvalue()
