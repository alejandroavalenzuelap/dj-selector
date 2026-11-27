#!/bin/bash
# Detiene DJ Selector y evita que se inicie solo al encender el Mac.
# (Para volver a activarlo, abre DJ Selector desde el Dock.)
launchctl unload -w "$HOME/Library/LaunchAgents/local.djselector.plist" 2>/dev/null
pkill -f "app.py --no-browser" 2>/dev/null
echo "DJ Selector detenido."
