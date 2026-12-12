"""Ámbito residencial del régimen de atípicos, derivado de los datos del caso.

La marca de SYSCO y el incremento numérico se conservan como observaciones;
no acreditan por sí solos todos los requisitos del artículo 92.1.
"""

import re
import unicodedata

from app.src.application.services.codigos_eps import codigos_del_caso


def categoria_normalizada(valor, eps_codigo=None):
    texto = str(valor or "").strip().upper()
    if re.fullmatch(r"\d+(?:\.0+)?", texto):
        texto = codigos_del_caso(eps_codigo).indicadores_tarjeta_lectura["catetar"].get(texto.split(".")[0].zfill(3), "")
    texto = "".join(c for c in unicodedata.normalize("NFD", texto)
                    if unicodedata.category(c) != "Mn")
    return " ".join(texto.split()) or None


def clase_categoria(categoria):
    if categoria in {"COMERCIAL", "COMERCIAL Y OTROS", "INDUSTRIAL", "ESTATAL"}:
        return "no_residencial"
    if categoria in {"DOMESTICO", "DOMESTICA", "DOM ANEXOS", "DOMESTICO BENEF", "SOCIAL"}:
        return "residencial"
    return None


def categoria_del_periodo(informe, periodo):
    """El registro mensual prevalece sobre la cabecera actual del suministro.

    Registros contradictorios o sin categoría reconocida no se completan con
    una moda histórica, porque podría pertenecer a otro régimen tarifario.
    """
    cabeceras = []
    for b in informe.bloques:
        entidad = b.entidad or {}
        if b.medio_id == "record_facturacion" and periodo:
            filas = []
            for r in entidad.get("registros") or []:
                try:
                    if f"{int(r['anio']):04d}-{int(r['mes']):02d}" == periodo:
                        filas.append(r)
                except (KeyError, TypeError, ValueError):
                    continue
            if filas:
                categorias = {categoria_normalizada(r.get("catetar"), informe.eps_codigo) for r in filas}
                categoria = next(iter(categorias)) if len(categorias) == 1 else None
                return {"categoria": categoria, "clase": clase_categoria(categoria),
                        "fuente_categoria": "record_facturacion.registros.catetar",
                        "categoria_en_conflicto": len(categorias) > 1}
        if b.medio_id == "tarjeta_lectura":
            categoria = categoria_normalizada(entidad.get("categoria"), informe.eps_codigo)
            if categoria:
                cabeceras.append(categoria)
    categorias = set(cabeceras)
    categoria = next(iter(categorias)) if len(categorias) == 1 else None
    return {"categoria": categoria, "clase": clase_categoria(categoria),
            "fuente_categoria": "tarjeta_lectura.categoria (cabecera)" if categorias else None,
            "categoria_en_conflicto": len(categorias) > 1}


def actualizar_regimen_consumo(informe):
    """Reinterpreta también hechos guardados por versiones anteriores.

    Se ejecuta al registrar medios y antes de fundamentar o dictaminar; el
    resultado no depende del orden de terminación de los medios paralelos.
    No modifica los textos editados del informe ni decisiones anteriores.
    """
    for bloque in informe.bloques:
        for h in bloque.hechos:
            if h.tipo not in {"lecturaMesReclamado", "facturacionMesReclamado"}:
                continue
            v = dict(h.valor or {})
            categoria = categoria_del_periodo(informe, h.periodo)
            v.update(categoria)
            v["regimen_residencial"] = (None if categoria["clase"] is None
                                         else categoria["clase"] == "residencial")
            base = v.setdefault("detalle_sin_regimen", h.detalle)
            # Los hechos antiguos afirmaban atipicidad legal a partir del
            # incremento; se conserva la evidencia numérica y la marca cruda.
            base = re.sub(r"\. Es un consumo atípico \([^)]*\)", "", base)
            if h.tipo == "lecturaMesReclamado":
                indicador = v.setdefault("atipico_indicador", v.get("atipico"))
                v["atipico"] = (False if v["regimen_residencial"] is False
                                else indicador if v["regimen_residencial"] is True else None)
            if categoria["clase"] == "no_residencial":
                nota = (f"Categoría {categoria['categoria']}, clase no residencial: "
                        "no corresponde el régimen residencial de consumo atípico (RC 92.1)")
            elif categoria["clase"] == "residencial":
                nota = (f"Categoría {categoria['categoria']}, clase residencial. "
                        "La marca de SYSCO o el incremento no acreditan por sí solos "
                        "el umbral de dos asignaciones de consumo del RC 92.1")
            else:
                nota = ("Categoría tarifaria desconocida o contradictoria: falta verificar "
                        "la clase antes de aplicar el régimen residencial de atípicos")
            h.valor = v
            h.detalle = base.rstrip(". ") + ". " + nota + "."


def situacion_categoria(informe):
    lecturas = [h for b in informe.bloques for h in b.hechos
                if h.tipo == "lecturaMesReclamado"]
    periodos = sorted({h.periodo for b in informe.bloques for h in b.hechos
                       if h.tipo in {"lecturaMesReclamado", "facturacionMesReclamado"}},
                      key=lambda p: p or "")
    por_periodo = {p: categoria_del_periodo(informe, p) for p in periodos}
    clases = {v["clase"] for v in por_periodo.values()}
    clase = next(iter(clases)) if len(clases) == 1 else None
    return {"clase": clase, "categorias_por_periodo": por_periodo,
            "regimen_residencial": (clase == "residencial") if clase else None,
            "lecturas": lecturas}


def contexto_categoria(situacion):
    partes = []
    for periodo, c in (situacion or {}).get("categorias_por_periodo", {}).items():
        partes.append(f"{periodo or 'período desconocido'}: categoría {c['categoria'] or 'desconocida'}, "
                      f"clase {c['clase'] or 'pendiente de verificar'} (fuente: {c['fuente_categoria']})")
    return "; ".join(partes)
