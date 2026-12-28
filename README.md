<p align="center">
  <img src="docs/icono.png" width="96" alt="Ícono de Winter Ecos">
</p>

<h1 align="center">Winter Ecos</h1>

<p align="center">
  Comparte en vivo el audio de tu PC con los teléfonos y computadoras de tu red local.<br>
  Sin apps que instalar en los oyentes: un código QR, un PIN y a escuchar.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/versión-1.1.0-7DD3FC?style=flat-square" alt="Versión 1.1.0">
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-38BDF8?style=flat-square" alt="Windows 10 y 11">
  <img src="https://img.shields.io/badge/Python-3.11%2B-5EEAD4?style=flat-square" alt="Python 3.11 o superior">
  <img src="https://img.shields.io/badge/licencia-MIT-8FA9BF?style=flat-square" alt="Licencia MIT">
</p>

---

<p align="center">
  <img src="docs/capturas/panel-anfitrion.png" width="62%" alt="Panel del anfitrión con PIN, código QR y lista de oyentes">
  &nbsp;
  <img src="docs/capturas/reproductor-movil.png" width="27%" alt="Reproductor en un teléfono, en modo Música">
</p>

## ¿Qué es?

Winter Ecos convierte tu PC en un **"parlante" para la red local**. Lo que suena en Windows (música, un video, un juego) se transmite en tiempo real a cualquier navegador conectado a la misma Wi-Fi. Los oyentes escanean un QR, escriben un PIN de 4 dígitos y escuchan.

## Funcionalidades

- **Captura del audio del sistema** (WASAPI *loopback*): no hace falta un cable ni un micrófono virtual.
- **Dos modos de escucha** que elige cada oyente:

  | Modo | Retardo | Pensado para |
  |---|---|---|
  | **Video** | ~0,1–0,2 s | Ver la pantalla de la PC con el audio sincronizado |
  | **Música** | ~1 s | Escuchar sin cortes, incluso con la pantalla del teléfono apagada |

  Al salir de la pestaña, el modo Video pasa solo a Música para no cortarse.
- **Panel del anfitrión**: PIN, QR, iniciar/pausar/detener, lista de oyentes con nombre y dispositivo, expulsar, elección de la red (útil con VirtualBox o VPN) y cierre del servidor.
- **Reproductor web** responsivo (móvil, tableta y escritorio) con visualizador de espectro en vivo, volumen, atajos de teclado (Espacio, M), Media Session (controles en la pantalla de bloqueo) y reconexión automática.
- **Resiliencia**: la captura se reinicia sola si falla o cambia el dispositivo de salida; el búfer se adapta a la red y se resincroniza con fundidos limpios.
- **PCs sin parlantes**: si Windows no tiene ninguna salida de audio, el panel lo explica y ofrece la solución (incluido el cable virtual [VB-CABLE](https://vb-audio.com/Cable/)); al aparecer una salida, la captura arranca sola. Con varias salidas, el panel permite elegir cuál capturar. Estas opciones solo se muestran cuando hacen falta.
- **Instalador de Windows** con acceso directo, menú Inicio, desinstalación y regla de firewall solo para redes privadas.

## Cómo funciona

```mermaid
flowchart LR
    A["Audio de Windows<br/>(WASAPI loopback)"] --> B["Hilo de captura<br/>MMCSS · Pro Audio"]
    B -->|PCM 48 kHz estéreo| C["Event loop<br/>FastAPI + uvicorn"]
    C -->|"/ws · control, estado,<br/>espectro del visualizador"| D["Navegador del oyente"]
    C -->|"/live · PCM por WebSocket<br/>(modo Video → Web Audio)"| D
    C -->|"/stream · WAV continuo<br/>(modo Música → audio nativo)"| D
    C -->|"/admin · solo localhost"| E["Panel del anfitrión"]
```

Decisiones de arquitectura destacadas:

- **Dos canales de audio con propósitos distintos.** El modo Música usa un `<audio>` nativo que reproduce un WAV continuo: el navegador lo gestiona como un reproductor multimedia y por eso sigue sonando en segundo plano. El modo Video usa PCM por WebSocket hacia Web Audio para el menor retardo posible.
- **Un solo dueño del estado.** Todo lo que modifica la sesión se ejecuta en el *event loop*; el hilo de captura solo publica con `call_soon_threadsafe`. No hay *locks*.
- **Colas con descarte del más antiguo** por oyente: un teléfono lento nunca frena a los demás.
- **El espectro se calcula en el servidor** y solo si alguien lo está mirando: el teléfono no gasta batería en la FFT.

## Seguridad

Pensada desde el diseño, no añadida al final:

| Riesgo | Mitigación |
|---|---|
| Fuerza bruta del PIN | Límite de 5 intentos por IP y bloqueo temporal; el bloqueo se comprueba **antes** de mirar el PIN |
| CSRF contra el panel | Validación de la cabecera `Origin` en toda petición que cambia estado |
| DNS rebinding | Validación de la cabecera `Host`; el panel solo responde a `localhost` |
| Secuestro de WebSocket | Comprobación de `Origin` en `/ws` y `/live` |
| XSS desde el nombre del oyente | Saneado en el servidor (caracteres de control, invisibles y de inversión de texto) y `textContent` en el cliente |
| Secretos en los registros | Filtro que oculta PIN y tokens (`?t=***`) antes de escribir el log |
| Sesiones | Tokens aleatorios de 192 bits comparados en tiempo constante; el PIN cambia en cada sesión |
| Configuración manipulada | `config.toml` validado con lista blanca, tipos y rangos; un valor malo nunca tumba el programa |
| Exposición en redes públicas | La regla de firewall del instalador permite conexiones **solo en redes privadas** |

> Limitación conocida: la red local usa HTTP, así que el audio y el PIN viajan sin cifrar dentro de la Wi-Fi. Es aceptable en una red doméstica de confianza; salir de la red local requeriría HTTPS.

## Instalación (usuarios)

1. Descarga `WinterEcos-Instalador-1.1.0.exe` desde [Releases](../../releases).
2. Ejecútalo y sigue el asistente (*Siguiente* → *Acepto* → *Instalar*).
3. Abre **Winter Ecos** desde el escritorio: se abre el panel en el navegador.
4. En el teléfono, conectado a la misma Wi-Fi, escanea el QR.

### Aviso "Windows protegió su PC"

Al abrir el instalador, Microsoft Defender SmartScreen puede mostrar este aviso. **No significa que se haya detectado algo malicioso**: el instalador no tiene firma digital y, al ser un programa nuevo, Windows todavía no lo conoce. Cada versión nueva parte sin reputación, así que el aviso puede reaparecer en cada release.

Para continuar:

1. Pulsa **Más información**.
2. Pulsa **Ejecutar de todas formas**.

Alternativa: clic derecho en el archivo → **Propiedades** → marca **Desbloquear** → **Aceptar**.

**Antes de hacerlo, verifica que el archivo es el original.** Cada release publica la huella SHA-256 de sus archivos. En PowerShell:

```powershell
Get-FileHash .\WinterEcos-Instalador-1.1.0.exe -Algorithm SHA256
```

El resultado debe coincidir (sin importar mayúsculas) con el de `SHA256SUMS.txt` en la página del release. Si no coincide, **no lo ejecutes**: el archivo fue modificado o la descarga está dañada. Descarga Winter Ecos solo desde la página de [Releases](../../releases) de este repositorio.

> Nunca desactives SmartScreen para instalar un programa: el aviso protege contra archivos de origen desconocido.

## Desarrollo

### Requisitos

- Windows 10 u 11 (la captura de audio usa WASAPI).
- Python 3.11 o superior (desarrollado con 3.14).

### Ejecutar desde el código

```powershell
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python server.py              # captura el audio real de Windows
python server.py --test-tone  # tono de prueba, para probar la red sin depender de la captura
```

Opciones: `--port 8100`, `--max-listeners 5`, `--config ruta\config.toml`, `--no-browser`, `--version`.

### Configuración

Al primer arranque se crea `%LOCALAPPDATA%\WinterEcos\config.toml` con comentarios. Prioridad: **argumento > archivo > valor predeterminado**.

| Opción | Predeterminado | Rango |
|---|---|---|
| `[servidor] puerto` | `8000` | 1024–65535 (si está ocupado, prueba los siguientes) |
| `[servidor] max_oyentes` | `10` | 1–50 |
| `[servidor] abrir_navegador` | `true` | — |
| `[audio] reserva_musica_s` | `3.0` | 0,5–10 |
| `[audio] reserva_video_s` | `0.2` | 0,1–1 |
| `[oyentes] modo_predeterminado` | `"video"` | `"video"` o `"musica"` |
| `[oyentes] retardo_max_musica_s` | `6.0` | 2–30 |
| `[oyentes] retardo_max_video_ms` | `350` | 150–1000 |

Los registros se guardan en `%LOCALAPPDATA%\WinterEcos\winter-ecos.log`.

### Construir el ejecutable y el instalador

1. Opcional: instala [Inno Setup 7](https://jrsoftware.org/isdl.php) para generar el instalador.
2. Doble clic en **`build.bat`**.

El script crea su propio entorno, construye con PyInstaller (modo carpeta, sin UPX, para reducir falsos positivos de antivirus) y verifica el paquete:

```
dist/
├── WinterEcos/WinterEcos.exe          # programa listo para usar
├── WinterEcos-portable-1.1.0.zip      # versión portátil
├── WinterEcos-Instalador-1.1.0.exe    # instalador (si Inno Setup está instalado)
└── SHA256SUMS.txt                     # huellas SHA-256 para el release
```

## Estructura del proyecto

```
├── server.py                 # servidor: captura, sesiones, canales de audio, panel
├── requirements.txt
├── build.bat                 # construir con doble clic
├── static/
│   ├── listen.html           # reproductor del oyente
│   ├── admin.html            # panel del anfitrión
│   └── assets/               # tema "Glaciar", fuente Inter, íconos y favicon
├── packaging/
│   ├── winter_ecos.spec      # receta de PyInstaller
│   ├── installer.iss         # instalador de Inno Setup
│   ├── build.ps1             # proceso completo de construcción
│   ├── make_icon.py          # generador del ícono (copo de nieve + nota)
│   ├── winter-ecos.ico       # ícono multirresolución (16–256 px)
│   └── LEEME.txt, PRIMER_USO.txt, LICENCIA.txt, version_info.txt
└── docs/                     # capturas para este README
```

## Limitaciones

- Solo para la red local, sin cifrado (HTTP).
- En iOS/Safari la reproducción en segundo plano no está garantizada.
- Algunos fabricantes de Android (Xiaomi, Samsung…) cortan el audio en segundo plano por ahorro de batería; el reproductor lo detecta y muestra una guía para desactivarlo.
- Con audífonos Bluetooth, el modo Video suma 0,15–0,3 s de retardo que la web no puede compensar.

## Créditos y licencia

Creado por **Jean Pierre Ramírez Tomalá (Winter)** · Ingeniería de Software, UPSE.

Distribuido bajo la [licencia MIT](packaging/LICENCIA.txt). Incluye la fuente [Inter](https://rsms.me/inter/) (SIL Open Font License 1.1) y bibliotecas de código abierto: FastAPI, uvicorn, websockets, NumPy, SoundCard, qrcode y psutil.
