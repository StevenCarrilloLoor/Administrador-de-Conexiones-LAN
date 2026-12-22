"""Maquetacion de Ajustes: el indice no puede tapar el contenido."""
import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[1] / "dashboard" / "styles.css").read_text(encoding="utf-8")


def _px(nombre: str) -> int:
    return int(re.search(rf"--{nombre}:(\d+)px", CSS).group(1))


def test_el_indice_deja_de_ser_fijo_cuando_el_contenido_baja_debajo():
    # El indice (.subnav) es sticky y sin fondo. Si el contenido no cabe a su
    # lado, flex-wrap lo baja debajo y, al desplazarse, el indice pegado arriba
    # tapaba el texto (visto a 1024 px de ancho, en la entrega anterior).
    assert re.search(r"\.settings\{[^}]*container-type:inline-size", CSS)
    indice = int(re.search(r"\.subnav\{flex:1 1 (\d+)px", CSS).group(1))
    cuerpo = int(re.search(r"\.settings-body\{flex:999 1 (\d+)px", CSS).group(1))
    hueco = _px("s7")
    corte = int(re.search(r"@container \(max-width: (\d+)px\)\{\s*\.subnav\{position:static", CSS).group(1))
    assert corte == indice + hueco + cuerpo - 1, "el corte debe coincidir con el punto en que se envuelve"
