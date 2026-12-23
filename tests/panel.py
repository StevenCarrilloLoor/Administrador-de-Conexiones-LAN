"""El panel tal y como lo carga index.html: app.js y styles.css más sus vistas, en ese orden.

Las pruebas que leen el texto del panel usan esto: leyendo solo app.js, lo que se muda a
dashboard/vistas/ dejaría de vigilarse sin que nada fallara.
"""
import re
from pathlib import Path

PANEL = Path(__file__).resolve().parents[1] / "dashboard"
INDEX = (PANEL / "index.html").read_text(encoding="utf-8")
GUIONES = re.findall(r'<script src="((?:app|vistas/[\w-]+)\.js)"', INDEX)
HOJAS = re.findall(r'<link rel="stylesheet" href="([\w/-]+\.css)"', INDEX)
APP_JS = "\n".join((PANEL / f).read_text(encoding="utf-8") for f in GUIONES)
CSS = "\n".join((PANEL / f).read_text(encoding="utf-8") for f in HOJAS)
