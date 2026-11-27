# 🎧 DJ Selector

App para DJs de eventos (matrimonios, cumpleaños, fiestas): encuentra tu música en tus discos duros,
arma el setlist por **momentos** del evento, ordénalo por **género y BPM** y expórtalo a **Serato**.

## Instalar en el Mac (una sola vez)
1. Descarga la app: **[DJ Selector (ZIP)](https://github.com/alejandroavalenzuelap/dj-selector/archive/refs/heads/main.zip)**
   (o en esta página: botón verde **Code → Download ZIP**). Haz doble clic en el ZIP para descomprimirlo.
2. En la carpeta descomprimida, haz **clic derecho → Abrir** sobre **`Instalar DJ Selector.command`** y confirma con **Abrir**.
3. Si aparece un aviso para instalar las "herramientas de línea de comandos", acéptalo y, al terminar, repite el paso 2.

El instalador deja **DJ Selector** en tu **Dock** y en `~/Applications`. Se abre en **su propia ventana** de Mac, con menús y ⌘Q para salir.
Si prefieres usarla en el navegador: menú **Ver → Abrir en el navegador**, o http://localhost:8765.
Después puedes borrar el ZIP y la carpeta descargada.

La app funciona como un servicio liviano que se inicia solo al encender el Mac, así el ícono del Dock la abre al instante.
Para apagarla del todo: `Detener DJ Selector.command` (se vuelve a activar al abrirla desde el Dock).
Tus datos quedan en `~/.djselector/` y el registro de errores en `~/.djselector/log.txt`.

## Actualizaciones
La app revisa sola si hay una versión nueva al abrirse y muestra un aviso con **Actualizar ahora**.
También puedes usar **Buscar actualizaciones** (abajo a la izquierda). No hace falta reinstalar:
tus eventos, biblioteca y BPM se conservan.

## Cómo se usa
El BPM calculado se marca con **≈**. Haz clic en cualquier BPM para corregirlo (con botones ×2 y ÷2 para salsa/merengue).

| Sección | Para qué |
|---|---|
| **Inicio** | Resumen de tu biblioteca y próximos eventos. |
| **Discos** | Elige tus discos (`/Volumes/...`) o carpetas y pulsa **Escanear**. El escaneo solo lee. Después **calcula el BPM** de las canciones que no lo traen (≈ 1 s por canción, en segundo plano). |
| **Biblioteca** | Busca, filtra por género o MP3/MP4, escucha con ▶, marca temas y agrégalos a un evento y momento. Con ⊖ (o seleccionando varias) quitas canciones de la lista sin borrar los archivos; se restauran desde la pestaña **Quitadas de la biblioteca**. |
| **Buscar lista** | Pega la lista del cliente (una canción por línea) y la app encuentra cada archivo en tus discos: 🟢 encontrada, 🟡 dudosa, 🔴 falta. |
| **Eventos** | Ficha del cliente, setlist por momentos (Recepción, Vals, Fiesta, Hora loca…), lista **No tocar**, ordenar y exportar. |
| **Duplicados** | Canciones repetidas (mismo artista, título y tipo). Sugiere conservar la de mejor calidad y mueve las demás a la **Papelera** (recuperables con *Poner atrás*). Los eventos pasan a usar la copia conservada. |

**Exportar** un evento:
- **Crate de Serato**: aparece en Serato dentro de *DJ Selector*. Si la música está en un disco externo, el crate se guarda en ese disco. Cierra Serato antes de exportar.
- **M3U**: lista para arrastrar a cualquier programa.
- **Copiar a carpeta**: archivos numerados (001, 002…) para un pendrive.
- **PDF para el cliente**: se abre listo para *Guardar PDF / Imprimir*.

### Uso sin instalar (alternativa)
```bash
pip3 install mutagen
python3 app.py
```
