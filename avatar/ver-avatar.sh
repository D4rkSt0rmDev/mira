#!/usr/bin/env bash
# Abre el avatar de Mira en el escritorio de la Jetson.
#
# Ningún navegador snap ve la GPU Tegra (drivers L4T fuera del confinamiento),
# así que el WebGL va por software. Medido en esta Jetson (ventana 760x860):
#   - Firefox (llvmpipe multihilo): ~23 fps  ← el que usamos
#   - Chromium (SwiftShader):       ~13 fps
# Desde otro dispositivo no hace falta nada: http://192.168.100.22:8890 (GPU real).
#
# Nota: renderizar en la propia Jetson cuesta CPU (compite con el ASR de Mira
# y puede contribuir al aviso de over-current). Para uso continuo es mejor
# verla desde el móvil/portátil.
exec firefox --new-window "http://127.0.0.1:8890/" -width 760 -height 860 "$@"
