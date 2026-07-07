#!/usr/bin/env bash
# Opens Mira's avatar on the Jetson's desktop, fullscreen (kiosk mode).
#
# No snap browser can see the Tegra GPU (L4T drivers are outside the
# confinement), so WebGL runs on software. Measured on this Jetson (760x860 window):
#   - Firefox (multi-threaded llvmpipe): ~23 fps  ← the one we use
#   - Chromium (SwiftShader):            ~13 fps
# Fullscreen renders more pixels than that 760x860 measurement, so expect a
# lower fps (the adaptive resolution in app.js will scale down to compensate).
# From another device nothing extra is needed: http://192.168.100.22:8890 (real GPU).
#
# Note: rendering on the Jetson itself costs CPU (competes with Mira's ASR
# and can contribute to the over-current warning). For continuous use it's
# better to view it from a phone/laptop.
# --kiosk hides all browser chrome; to exit, switch windows (Alt+Tab) and
# kill it with `pkill firefox`, or Ctrl+Alt+F4 depending on the window manager.
exec firefox --kiosk "http://127.0.0.1:8890/" "$@"
