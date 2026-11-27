#!/bin/bash
# Instalador de DJ Selector para macOS.
# Doble clic en este archivo (la primera vez: clic derecho → Abrir).
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/Library/Application Support/DJ Selector"
APP="$HOME/Applications/DJ Selector.app"

echo "🎧 Instalando DJ Selector…"

PY=""
for p in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$p" ] && "$p" -c "import sys" >/dev/null 2>&1; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  echo "❌ No se encontró Python 3."
  echo "   Ejecuta en Terminal:  xcode-select --install   y luego vuelve a abrir este instalador."
  read -n 1 -s -r -p "Presiona una tecla para salir…"; exit 1
fi
echo "✔ Python: $PY"

for pkg in mutagen numpy; do
  if ! "$PY" -c "import $pkg" >/dev/null 2>&1; then
    echo "• Instalando $pkg…"
    "$PY" -m pip install --user --quiet --disable-pip-version-check --no-warn-script-location "$pkg" \
      || "$PY" -m pip install --user --quiet --break-system-packages "$pkg"
  fi
done
"$PY" -c "import mutagen" && echo "✔ mutagen listo (lee título, artista, género y BPM)"
"$PY" -c "import numpy" && echo "✔ numpy listo (calcula el BPM)" || echo "⚠ numpy no se instaló: el cálculo de BPM no estará disponible"

mkdir -p "$DEST" "$HOME/.djselector"
cp -R "$SRC/app.py" "$SRC/bpm.py" "$SRC/version.json" "$SRC/static" "$DEST/"
echo "✔ Archivos copiados a: $DEST"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
mkdir -p "$HOME/.djselector" "$HOME/Library/LaunchAgents"

# El servidor corre como servicio de macOS (launchd): no se cierra al cerrar ventanas
# y se inicia solo al encender el Mac. Consume casi nada mientras no se usa.
AGENT="$HOME/Library/LaunchAgents/local.djselector.plist"
cat > "$AGENT" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.djselector</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>$DEST/app.py</string><string>--no-browser</string></array>
  <key>WorkingDirectory</key><string>$DEST</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$HOME/.djselector/log.txt</string>
  <key>StandardErrorPath</key><string>$HOME/.djselector/log.txt</string>
</dict></plist>
PL
pkill -f "app.py --no-browser" 2>/dev/null || true
launchctl unload "$AGENT" 2>/dev/null || true
launchctl load -w "$AGENT"
echo "✔ Servicio DJ Selector iniciado"

cat > "$APP/Contents/MacOS/DJSelector" <<'SH'
#!/bin/bash
PORT=8765
up() { /usr/bin/curl -s -o /dev/null "http://localhost:$PORT/api/status"; }
if ! up; then
  launchctl load -w "$HOME/Library/LaunchAgents/local.djselector.plist" 2>/dev/null
  launchctl kickstart -k "gui/$(id -u)/local.djselector" 2>/dev/null
  for i in $(seq 1 40); do up && break; sleep 0.25; done
fi
if up; then
  open "http://localhost:$PORT"
else
  ERR=$(tail -n 6 "$HOME/.djselector/log.txt" 2>/dev/null | tr '"' "'")
  osascript -e "display dialog \"DJ Selector no pudo iniciar.\n\n$ERR\" buttons {\"OK\"} with icon caution"
fi
SH
chmod +x "$APP/Contents/MacOS/DJSelector"

cat > "$APP/Contents/Info.plist" <<'PL'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>DJ Selector</string>
  <key>CFBundleDisplayName</key><string>DJ Selector</string>
  <key>CFBundleIdentifier</key><string>local.djselector</string>
  <key>CFBundleVersion</key><string>2.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>DJSelector</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSUIElement</key><false/>
</dict></plist>
PL

# Ícono (usa herramientas que trae macOS)
TMP="$(mktemp -d)"
if qlmanage -t -s 1024 -o "$TMP" "$SRC/mac/icon.svg" >/dev/null 2>&1 && [ -f "$TMP/icon.svg.png" ]; then
  mkdir -p "$TMP/AppIcon.iconset"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$TMP/icon.svg.png" --out "$TMP/AppIcon.iconset/icon_${s}x${s}.png" >/dev/null
    d=$((s*2)); sips -z $d $d "$TMP/icon.svg.png" --out "$TMP/AppIcon.iconset/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$TMP/AppIcon.iconset" -o "$APP/Contents/Resources/AppIcon.icns" && echo "✔ Ícono creado"
fi
rm -rf "$TMP"
touch "$APP"

echo "• Creando la ventana propia de la app (puede tardar 1 minuto)…"
"$PY" "$DEST/app.py" --build-window || true

# Agregar al Dock (si no está)
if ! defaults read com.apple.dock persistent-apps 2>/dev/null | grep -q "DJ%20Selector.app"; then
  defaults write com.apple.dock persistent-apps -array-add "<dict><key>tile-data</key><dict><key>file-data</key><dict><key>_CFURLString</key><string>file://$APP/</string><key>_CFURLStringType</key><integer>15</integer></dict></dict></dict>"
  killall Dock
  echo "✔ Agregado al Dock"
fi

echo ""
echo "✅ ¡Listo! DJ Selector está en tu Dock y en: $APP"
open "$APP"
