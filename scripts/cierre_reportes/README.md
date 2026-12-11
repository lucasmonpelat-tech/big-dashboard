# Armado mensual del factsheet y el pitch book (plantilla: Octubre-2026)

Los scripts de Septiembre se perdieron (vivian en el scratchpad). Estos son los de Octubre-2026:
- `common.py` — helpers (reemplazo de texto entre runs, barras freeform, redondeo por resto mayor).
- `build_fs_oct2026.py` / `build_pb_oct2026.py` — copian el deck del mes anterior y reescriben por shape_id.
  Cada mes: cambiar SRC/OUT, los diccionarios de valores (Maximus) y revisar los shape_id.
- `moneda_exposure.py` — exposicion por moneda (mapa por ticker del commit inicial de funds_metadata.js). Calibrado: reproduce Sep.
Notas: el TEMP del script de PowerPoint exporta el PDF (COM). Verificar con `verificar_reportes.bat Octubre`.

## Noviembre-2026
`build_fs_nov2026.py` / `build_pb_nov2026.py` (copian el deck de Octubre; valores de Maximus arriba de cada script) y `redraw_pie_regional.py --deck ... --vals NA,EU,LA,UK,JP,OT`.
Orden: build_fs -> redraw_pie_regional -> build_pb -> exportar PDF con PowerPoint COM -> `verificar_reportes.bat Noviembre`.
Novedades: imagen de crecimiento (Maximus la manda JPEG y con otro estilo; se convierte a PNG y se corre 0,2" para no pisar la etiqueta del donut), pie "Noviembre 2026" sin wrap, columnas de capturas 5A restauradas en S8 del pitch (clonadas del deck de Septiembre).

## Parche de la torta 30/40/30 (slide 7) y logo de MFS (slide 11) — pitch book
`python scripts/cierre_reportes/patch_pb_slide7_torta_y_mfs.py "<pitch book .pptx>" "<factsheet .pptx>"`
La torta de la slide 7 eran 3 PNG pegados (dibujados ~25/25/50 con etiqueta 30/30/40); se redibuja con angulos reales.
Es idempotente. Correrlo sobre el pitch book de cada mes si se rearma desde el deck anterior sin esos cambios, y re-exportar el PDF.

## Logos de GAM y Morgan Stanley en la slide 9 (Renta fija) — pitch book
`python scripts/cierre_reportes/patch_pb_slide9_gam_ms.py "<pitch book .pptx>"` — pedido de Fer (Nov-2026). Logos en `assets/` (de los factsheets de GAM y de MS en Research Fondos).
Idempotente. Si se rearma el pitch book desde el deck anterior sin estos logos, volver a correrlo y re-exportar el PDF.
