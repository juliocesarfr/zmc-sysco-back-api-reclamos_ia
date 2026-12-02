"""Detección y extracción de informes operacionales narrativos y formularios."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf


_INICIO_SECCION_II = re.compile(
    r"II\s*\)\s*An[aá]lisis\s+Ubicaci[oó]n\s+y\s+horario\s+de\s+abastecimiento\s*:",
    re.IGNORECASE,
)
_SIGUIENTE_SECCION = re.compile(r"\bIII\s*\)", re.IGNORECASE)


@dataclass
class InformeTecnicoOperacional:
    nombre_archivo: str
    paginas: list[int]
    texto_extraido: str
    formato: str = "narrativo"
    campos_formulario: dict = field(default_factory=dict)
    identificacion: dict = field(default_factory=dict)


def _normalizar(texto: str) -> str:
    return " ".join(
        "".join(c for c in unicodedata.normalize("NFD", texto) if not unicodedata.combining(c))
        .upper().split()
    )


def _es_formulario(texto: str) -> bool:
    normalizado = _normalizar(texto)
    return all(marca in normalizado for marca in (
        "INFORME TECNICO OPERACIONAL", "DATOS DEL PREDIO",
        "REPORTE DE INTERRUPCIONES", "REPORTE DE VALVULAS DE PURGA DE AIRE",
    ))


def _buscar_etiqueta(pagina: pymupdf.Page, etiqueta: str, palabras=None) -> list[pymupdf.Rect]:
    """Busca por palabras normalizadas conservando sus coordenadas."""
    if palabras is None:
        palabras = pagina.get_text("words", sort=True)
    normalizar = lambda s: re.sub(r"[^A-Z0-9]", "", _normalizar(s))
    objetivo = [normalizar(p) for p in etiqueta.split()]
    resultado = []
    for i in range(len(palabras) - len(objetivo) + 1):
        tramo = palabras[i:i + len(objetivo)]
        if [normalizar(p[4]) for p in tramo] == objetivo:
            caja = pymupdf.Rect(tramo[0][:4])
            for palabra in tramo[1:]:
                caja |= pymupdf.Rect(palabra[:4])
            resultado.append(caja)
    return resultado


def _campo_casilla(pagina: pymupdf.Page, etiqueta: str, opciones: tuple[str, str], palabras=None, regiones=None) -> dict:
    """Lee una X dentro de la casilla, no por proximidad a la opción."""
    resultado = {"valor": None, "cita": None, "pagina": pagina.number + 1,
                 "metodo": "casilla", "estado": "requiere_revision"}
    if palabras is None:
        palabras = pagina.get_text("words", sort=True)
    filas = _buscar_etiqueta(pagina, etiqueta, palabras)
    if len(filas) != 1:
        return {**resultado, "motivo": "Fila ausente o ambigua"}
    fila = filas[0]
    centro_y = (fila.y0 + fila.y1) / 2
    tolerancia = max(fila.height, 4)
    # Algunas versiones exportan las casillas como imágenes pequeñas, aunque
    # las X siguen siendo texto. Ambas representaciones conservan su posición.
    if regiones is None:
        regiones = [d["rect"] for d in pagina.get_drawings()]
        regiones.extend(pymupdf.Rect(i["bbox"]) for i in pagina.get_image_info())
    rectangulos = [r for r in regiones
                  if r.width > 0 and 0.6 <= r.width / max(r.height, 0.1) <= 1.6
                  and fila.height <= r.height <= fila.height * 4]
    candidatos = []
    for opcion in opciones:
        cajas = [r for r in _buscar_etiqueta(pagina, opcion, palabras)
                 if r.x0 >= fila.x1 and abs((r.y0 + r.y1) / 2 - centro_y) <= tolerancia]
        if len(cajas) != 1:
            return {**resultado, "motivo": "Opciones ausentes o ambiguas"}
        texto = cajas[0]
        cajas_marca = [r for r in rectangulos if -1 <= r.x0 - texto.x1 <= texto.height * 3
                       and abs((r.y0 + r.y1) / 2 - centro_y) <= tolerancia]
        if not cajas_marca:
            return {**resultado, "motivo": "No se localizó la casilla"}
        candidatos.append(min(cajas_marca, key=lambda r: abs(r.x0 - texto.x1)))
    if candidatos[0] == candidatos[1]:
        return {**resultado, "motivo": "Las opciones comparten casilla"}
    seleccionadas = []
    for indice, caja in enumerate(candidatos):
        marcas = [p for p in palabras if p[4].upper() == "X"
                  and caja.contains(pymupdf.Point((p[0] + p[2]) / 2, (p[1] + p[3]) / 2))]
        if marcas:
            seleccionadas.append(indice)
    if len(seleccionadas) == 1:
        indice = seleccionadas[0]
        return {**resultado, "valor": indice == 0, "cita": f"{etiqueta}: {opciones[indice]}",
                "estado": "verificado", "region": list(candidatos[indice])}
    return {**resultado, "motivo": "Sin marca X legible o ambas opciones marcadas"}


def campo_horario(texto: str) -> dict:
    encontrado = re.search(r"HORA\s+DE\s+SUMINISTRO\s*:?\s*(.*?)\s*FUENTE\s+DE\s+ABASTECIMIENTO", texto, re.I | re.S)
    campo = {"valor": None, "cita": None, "continuo": None, "intervalos": []}
    if not encontrado:
        return campo
    horario = " ".join(encontrado.group(1).split())
    campo.update(valor=horario, cita=f"HORA DE SUMINISTRO: {horario}")
    patron = r"(\d{1,2}):(\d{2})\s*(?:A|HASTA|[-–])\s*(\d{1,2}):(\d{2})"
    tramos = list(re.finditer(patron, horario, re.I))
    resto = re.sub(patron, "", horario, flags=re.I)
    if not tramos or re.sub(r"[\s,;\-–Yy]", "", resto):
        return campo
    cobertura = []
    intervalos = []
    for tramo in tramos:
        h1, m1, h2, m2 = map(int, tramo.groups())
        if not (0 <= h1 < 24 and 0 <= m1 < 60 and 0 <= h2 <= 24 and 0 <= m2 < 60 and (h2 != 24 or m2 == 0)):
            return campo
        inicio, fin = h1 * 60 + m1, h2 * 60 + m2
        if inicio == fin:
            return campo  # No asumir que dos horas iguales significan 24 horas.
        intervalos.append({"inicio": f"{h1:02}:{m1:02}", "fin": f"{h2:02}:{m2:02}"})
        cobertura.extend([(inicio, fin)] if fin > inicio else [(inicio, 1440), (0, fin)])
    cubierto = 0
    for inicio, fin in sorted(cobertura):
        if inicio > cubierto:
            break
        cubierto = max(cubierto, fin)
    return {**campo, "continuo": cubierto == 1440, "intervalos": intervalos}



def identificacion_desde_texto(texto: str) -> dict:
    """Identificadores del documento, independientes del reclamo abierto."""
    texto = " ".join((texto or "").split())
    patrones = {
        "numero_informe": r"N[°ºo]?\s*INFORME\s*:\s*(\d+)",
        "codigo_reclamo": r"N[°ºo]?\s*RECLAMO\s*:\s*(\d+)",
        "suministro": r"SUMINISTRO\s*:\s*(\d+)",
        "fecha_informe": r"FECHA\s+INFORME\s*:\s*(\d{1,2}/\d{1,2}/\d{4})",
        "titular": r"NOMBRES\s+Y\s+APELLIDOS\s*:\s*(.*?)\s+MESES\s+RECLAMADOS",
        "meses_reclamados": r"MESES\s+RECLAMADOS\s*:\s*(.*?)\s+REP[OÓ]RTE\s+DE\s+CONTINUIDAD",
    }
    resultado = {}
    for nombre, patron in patrones.items():
        encontrado = re.search(patron, texto, re.I)
        resultado[nombre] = encontrado.group(1).strip() if encontrado else None
    return resultado


class PreTecnicoOperacionalService:
    """Detecta el formato y extrae la evidencia operacional sin consultar un LLM."""

    def preprocesar(self, ruta_pdf: Path, nombre_archivo: str) -> InformeTecnicoOperacional:
        with pymupdf.open(ruta_pdf) as documento:
            paginas = [pagina.get_text("text") for pagina in documento]
            narrativo = bool(_INICIO_SECCION_II.search("\n".join(paginas)))
            formulario = any(_es_formulario(texto) for texto in paginas)
            if narrativo and formulario:
                raise ValueError("El PDF contiene ambos formatos de informe; no se puede seleccionar uno de forma inequ?voca.")
            if formulario:
                return self._extraer_formulario(documento, nombre_archivo)
            if narrativo:
                return self._extraer_narrativo(paginas, nombre_archivo)
            raise ValueError(
                "Formato de informe t?cnico operacional no reconocido. Se espera un informe "
                "narrativo con secci?n II o un formulario de reportes operacionales con texto seleccionable."
            )

    def _extraer_narrativo(self, paginas: list[str], nombre_archivo: str) -> InformeTecnicoOperacional:
        texto_completo = "\n".join(paginas)
        inicio = _INICIO_SECCION_II.search(texto_completo)
        assert inicio is not None
        fin = _SIGUIENTE_SECCION.search(texto_completo, inicio.end())
        limite = fin.start() if fin else len(texto_completo)
        texto = texto_completo[inicio.start():limite]
        texto = re.sub(r"[??]", " ", texto)
        texto = re.sub(r"\s+", " ", texto).strip()
        if len(texto) < 40:
            raise ValueError("La secci?n II del informe no contiene texto utilizable.")
        paginas_seccion = []
        offset = 0
        for numero, contenido in enumerate(paginas, 1):
            if offset < limite and offset + len(contenido) > inicio.start() and contenido.strip():
                paginas_seccion.append(numero)
            offset += len(contenido) + 1
        return InformeTecnicoOperacional(nombre_archivo, paginas_seccion, texto, "narrativo", identificacion=identificacion_desde_texto(texto_completo))

    def _extraer_formulario(self, documento: pymupdf.Document, nombre_archivo: str) -> InformeTecnicoOperacional:
        fragmentos = []
        paginas = []
        definiciones = (
            ("interrupciones", "En el periodo reclamado hubo interrupciones en el abastecimiento", ("SI", "NO")),
            ("reporte_interrupciones_adjunto", "Se adjunta reporte de interrupciones en las fuentes de abastecimiento en los meses reclamados", ("SI", "NO")),
            ("vpa_existe", "Existencia de VPA en la zona", ("Si hay VPA", "No hay VPA")),
            ("vpa_operativa", "Estado de la VPA", ("Operativa", "Inoperativa")),
            ("plano_curvas_adjunto", "Se anexa plano de curvas de nivel", ("SI", "NO")),
        )
        campos = {}
        for numero, pagina in enumerate(documento, 1):
            if not _es_formulario(pagina.get_text()):
                continue
            texto = pagina.get_text(sort=True)
            # El orden visual conserva los valores dentro de presi?n, observaciones y conclusiones.
            # Las filas con casillas se sustituyen por respuestas resueltas geom?tricamente.
            if paginas:
                raise ValueError("El PDF contiene más de un formulario operacional; seleccione un solo informe.")
            palabras = pagina.get_text("words", sort=True)
            regiones = [d["rect"] for d in pagina.get_drawings()]
            regiones.extend(pymupdf.Rect(i["bbox"]) for i in pagina.get_image_info())
            campos = {clave: _campo_casilla(pagina, etiqueta, opciones, palabras, regiones)
                      for clave, etiqueta, opciones in definiciones}
            campos["horario"] = {**campo_horario(texto), "pagina": numero, "metodo": "texto"}
            # Mantener todo el texto, sin depender de títulos que delimitan secciones.
            respuestas = [f"{etiqueta}: {opciones[0] if campos[clave]['valor'] is True else opciones[1] if campos[clave]['valor'] is False else 'No determinada'}."
                          for clave, etiqueta, opciones in definiciones]
            fragmentos.append("\n".join([texto, *respuestas]))
            paginas.append(numero)
        texto = re.sub(r"\s+", " ", "\n".join(fragmentos)).strip()
        return InformeTecnicoOperacional(nombre_archivo, paginas, texto, "formulario", campos, identificacion_desde_texto(texto))
