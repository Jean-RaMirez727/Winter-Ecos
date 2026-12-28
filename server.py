r"""Winter Ecos 1.1 — transmite el audio de la PC a navegadores de la red local.

Canales de cada oyente:
    WebSocket /ws       -> control: autenticación, estado, visualizador, modo elegido.
    HTTP      /stream   -> modo Música: WAV continuo en un <audio> nativo (sigue en 2.º plano).
    WebSocket /live     -> modo Video: PCM directo a Web Audio, ~0,1-0,2 s de retardo.

Uso:
    python server.py               # captura el audio real de Windows (loopback)
    python server.py --test-tone   # tono de prueba para probar la red
    python server.py --no-browser  # no abrir el panel automáticamente
    python server.py --port 8100   # puerto inicial (si está ocupado, prueba los siguientes)
    python server.py --max-listeners 5

Configuración: %LOCALAPPDATA%\WinterEcos\config.toml (se crea sola la primera vez).
Prioridad: argumento de la línea de comandos > config.toml > valor predeterminado.
"""
import argparse
import asyncio
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import struct
import sys
import threading
import tomllib
import unicodedata
import time
import webbrowser
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import numpy as np
import qrcode
import qrcode.image.svg
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

try:                        # nombres de adaptadores ("Wi-Fi", "VirtualBox…"); opcional
    import psutil
except ImportError:         # pragma: no cover
    psutil = None

log = logging.getLogger("ecos")

APP_VERSION = "1.1.0"
# Empaquetado con PyInstaller, los archivos de datos viven en sys._MEIPASS, no junto a server.py.
FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
# Un .exe sin ventana tiene stdout/stderr en None: cualquier print o librería que escriba ahí
# rompería el programa. Se anota si había consola y se redirigen a "ningún lugar".
HAS_CONSOLE = sys.stderr is not None
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
INSTANCE_MUTEX = "WinterEcos.Instance"     # el instalador usa el mismo nombre (AppMutex)

# ---------------------------------------------------------------- configuración
SAMPLE_RATE = 48_000
CHANNELS = 2
BITS = 16
FRAMES_PER_CHUNK = 960      # 20 ms por paquete
CHUNK_SECONDS = FRAMES_PER_CHUNK / SAMPLE_RATE
MAX_LISTENERS = 10
DEFAULT_PORT = 8000
PORT_ATTEMPTS = 20          # si el puerto está ocupado, se prueban los siguientes
PORT = DEFAULT_PORT         # puerto real en uso (se fija al arrancar)
STATIC = BASE_DIR / "static"
LOCALHOST = {"127.0.0.1", "::1"}
LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}

# Colas por oyente: el modo Música prioriza no perder audio; el modo Video, el presente.
STREAM_QUEUE = 150          # 3 s de reserva en el servidor (Música)
LIVE_QUEUE = 10             # 0,2 s (Video): lo viejo se descarta
SILENCE_AFTER = 0.1
SILENCE = bytes(int(SILENCE_AFTER * SAMPLE_RATE) * CHANNELS * BITS // 8)

# Sesiones
SESSION_GRACE = 45.0
TOMBSTONE_TTL = 600.0
TICK = 1.0

# Visualizador
VIZ_BANDS = 32
VIZ_EVERY = 3
VIZ_DB_RANGE = (-60.0, -6.0)

# Límite de intentos de PIN (por IP)
PIN_MAX_FAILURES = 5
PIN_WINDOW = 60.0
PIN_LOCKOUT = 60.0

# Supervisor de captura
RETRY_MIN = 1.0
RETRY_MAX = 10.0
RETRY_NO_DEVICE = 3.0       # sin salida de audio: se revisa seguido para detectarla en cuanto aparezca
VIRTUAL_CABLE_URL = "https://vb-audio.com/Cable/"
HEALTHY_RUN = 5.0
NO_SIGNAL_AFTER = 2.0
DEVICE_CHECK_EVERY = 50

NAME_MAX = 30               # largo máximo del nombre que escribe el oyente

CONFIG_TEMPLATE = """\
# Configuración de Winter Ecos
# Si un valor no es válido, se usa el predeterminado y se anota en el registro.
# Los argumentos de la línea de comandos tienen prioridad sobre este archivo.

[servidor]
puerto = 8000              # 1024 a 65535 (si está ocupado, se prueban los siguientes)
abrir_navegador = true     # abrir el panel al iniciar
max_oyentes = 10           # 1 a 50

[audio]
reserva_musica_s = 3.0     # audio guardado por oyente en modo Música: 0.5 a 10
reserva_video_s = 0.2      # audio guardado por oyente en modo Video: 0.1 a 1.0

[oyentes]
modo_predeterminado = "video"   # "video" o "musica" (el oyente puede cambiarlo)
retardo_max_musica_s = 6.0      # por encima, el búfer se reinicia limpio: 2 a 30
retardo_max_video_ms = 350      # por encima, se resincroniza: 150 a 1000
"""


@dataclass
class Settings:
    port: int = DEFAULT_PORT
    open_browser: bool = True
    max_listeners: int = 10
    music_reserve: float = 3.0
    video_reserve: float = 0.2
    default_mode: str = "video"
    music_max_latency: float = 6.0
    video_max_latency_ms: int = 350


# (sección, clave) -> (atributo, tipo, validación). Lista blanca: lo demás se ignora.
SETTING_FIELDS = {
    ("servidor", "puerto"):             ("port", int, lambda v: 1024 <= v <= 65535),
    ("servidor", "abrir_navegador"):    ("open_browser", bool, None),
    ("servidor", "max_oyentes"):        ("max_listeners", int, lambda v: 1 <= v <= 50),
    ("audio", "reserva_musica_s"):      ("music_reserve", float, lambda v: 0.5 <= v <= 10),
    ("audio", "reserva_video_s"):       ("video_reserve", float, lambda v: 0.1 <= v <= 1.0),
    ("oyentes", "modo_predeterminado"): ("default_mode", str, lambda v: v in ("video", "musica")),
    ("oyentes", "retardo_max_musica_s"): ("music_max_latency", float, lambda v: 2 <= v <= 30),
    ("oyentes", "retardo_max_video_ms"): ("video_max_latency_ms", int, lambda v: 150 <= v <= 1000),
}

SETTINGS = Settings()


def load_settings(path: Path) -> Settings:
    """Lee config.toml validando cada valor. Un archivo de configuración también es
    entrada no confiable: un valor malo nunca debe tumbar el programa."""
    settings = Settings()
    if not path.exists():
        try:
            path.write_text(CONFIG_TEMPLATE, encoding="utf-8")
            log.info("Configuración creada con valores predeterminados: %s", path)
        except OSError as exc:
            log.warning("No se pudo crear %s: %s", path, exc)
        return settings
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        log.warning("config.toml no se pudo leer (%s): se usan valores predeterminados", exc)
        return settings

    for section, values in data.items():
        if not isinstance(values, dict):
            log.warning("Opción fuera de sección en config.toml: %s (se ignora)", section)
            continue
        for key, value in values.items():
            spec = SETTING_FIELDS.get((section, key))
            if spec is None:
                log.warning("Opción desconocida [%s] %s (se ignora)", section, key)
                continue
            attr, kind, valid = spec
            if kind is float and type(value) is int:
                value = float(value)                      # 3 en lugar de 3.0 también vale
            # type() y no isinstance(): en Python, True es un int y no debe pasar como número
            if type(value) is not kind or (valid is not None and not valid(value)):
                log.warning("[%s] %s = %r no es válido: se usa %r", section, key, value, getattr(settings, attr))
                continue
            setattr(settings, attr, value)
    return settings


def apply_settings(settings: Settings) -> None:
    global SETTINGS, MAX_LISTENERS, STREAM_QUEUE, LIVE_QUEUE
    SETTINGS = settings
    MAX_LISTENERS = settings.max_listeners
    STREAM_QUEUE = max(1, round(settings.music_reserve / CHUNK_SECONDS))
    LIVE_QUEUE = max(1, round(settings.video_reserve / CHUNK_SECONDS))


def tuning() -> dict:
    """Parámetros que el reproductor necesita conocer (vienen de la configuración)."""
    return {
        "defaultMode": "music" if SETTINGS.default_mode == "musica" else "video",
        "musicMaxLatency": SETTINGS.music_max_latency,
        "videoMaxLatency": SETTINGS.video_max_latency_ms / 1000,
    }


# ------------------------------------------------ identificación del oyente
def clean_name(raw: str) -> str | None:
    """Nombre escrito por el oyente: se quitan caracteres de control e invisibles
    (incluidos los que invierten el texto, usados para disfrazar nombres) y se recorta."""
    # Saltos de línea y tabulaciones pasan a espacio (separan palabras); el resto de
    # controles e invisibles se elimina.
    visible = "".join(" " if ch.isspace() else ch for ch in raw
                      if ch.isspace() or not unicodedata.category(ch).startswith("C"))
    text = " ".join(visible.split())[:NAME_MAX]
    return text or None


def describe_device(user_agent: str) -> str:
    """Sistema y navegador a partir del User-Agent. El modelo casi nunca está:
    Chrome lo oculta desde 2023 y la alternativa (Client Hints) exige HTTPS."""
    ua = user_agent[:512]
    system = ("iPhone" if "iPhone" in ua else "iPad" if "iPad" in ua
              else "Android" if "Android" in ua else "Windows" if "Windows" in ua
              else "macOS" if "Mac OS X" in ua else "Linux" if "Linux" in ua else "Otro")
    browser = ("Samsung Internet" if "SamsungBrowser" in ua else "Edge" if "Edg" in ua
               else "Opera" if "OPR/" in ua else "Firefox" if ("Firefox" in ua or "FxiOS" in ua)
               else "Chrome" if ("Chrome" in ua or "CriOS" in ua) else "Safari" if "Safari" in ua
               else "Navegador")
    match = re.search(r"Android [\d.]+; ([^;)]+?)(?: Build/[^;)]*)?[;)]", ua)
    model = match.group(1).strip() if match else ""
    parts = [system, browser]
    # "K" es el modelo genérico de Chrome; "Mobile"/"Tablet" los pone Firefox en ese lugar
    if model and model not in ("K", "wv", "Linux", "Mobile", "Tablet"):
        parts.insert(1, model)
    return " · ".join(parts)


# Adaptadores que casi nunca son la red Wi-Fi/LAN real
VIRTUAL_HINTS = ("virtualbox", "vmware", "vethernet", "hyper-v", "wsl", "loopback",
                 "tailscale", "zerotier", "hamachi", "vpn", "tap", "tun", "docker", "bluetooth")

State = Literal["live", "paused", "stopped"]
Mode = Literal["video", "music"]

CLOSE_REASONS = {
    4001: "PIN incorrecto",
    4002: "Sala llena",
    4003: "Transmisión detenida",
    4004: "Expulsado por el anfitrión",
    4005: "Demasiados intentos",
    4006: "Sesión expirada",
    4008: "El anfitrión cerró Winter Ecos",
}


# ---------------------------------------------------------------- registros (logging)
def log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    path = Path(base) / "WinterEcos"
    path.mkdir(parents=True, exist_ok=True)
    return path


class RedactSecrets(logging.Filter):
    """Oculta PIN y tokens en los registros (uvicorn escribe las URL completas).

    Un secreto en un log es un secreto filtrado: cualquiera que lea el archivo
    podría secuestrar una sesión.
    """
    PATTERN = re.compile(r"([?&](?:pin|t)=)[^&\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "=" in message:
            record.msg = self.PATTERN.sub(r"\1***", message)
            record.args = None
        return True


def setup_logging() -> Path:
    """Registros a archivo siempre, y a consola solo si existe.

    En un .exe sin ventana, sys.stderr es None: escribir ahí rompería el
    programa, así que ese handler simplemente no se crea.
    """
    path = log_dir() / "winter-ecos.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    handlers: list[logging.Handler] = [
        RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")]
    if HAS_CONSOLE:
        handlers.append(logging.StreamHandler(sys.stderr))
    for handler in handlers:
        handler.setFormatter(fmt)
        handler.addFilter(RedactSecrets())
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)   # sin una línea por petición
    return path


# ---------------------------------------------------------------- arranque del .exe
def show_error(message: str) -> None:
    """Sin consola, un error solo en el registro es invisible: se muestra también en una ventana."""
    log.error(message)
    if sys.platform == "win32" and not HAS_CONSOLE:
        import ctypes
        with suppress(OSError, AttributeError):
            ctypes.windll.user32.MessageBoxW(None, message, "Winter Ecos", 0x10)   # 0x10 = ícono de error


def fatal(message: str) -> None:
    show_error(message)
    raise SystemExit(1)


_instance_mutex = None


def acquire_single_instance() -> bool:
    """Evita dos copias abiertas a la vez (dos doble clic). Devuelve False si ya hay una.
    Se usa un mutex con nombre de Windows: el sistema lo libera solo si el programa se cierra
    o falla, así que nunca queda "trabado" como podría pasar con un archivo de bloqueo."""
    global _instance_mutex
    if sys.platform != "win32":
        return True
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    _instance_mutex = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX)
    return ctypes.get_last_error() != 183                          # 183 = ERROR_ALREADY_EXISTS


def instance_file() -> Path:
    return log_dir() / "instance.json"


def open_running_panel() -> None:
    """Segunda apertura: en lugar de otro servidor, se abre el panel del que ya funciona."""
    try:
        port = int(json.loads(instance_file().read_text(encoding="utf-8"))["port"])
        webbrowser.open(f"http://localhost:{port}/admin")
        log.info("Winter Ecos ya estaba abierto: se abrió su panel (puerto %d)", port)
    except (OSError, ValueError, KeyError, TypeError):
        show_error("Winter Ecos ya se está ejecutando.\nBúscalo en el navegador o ciérralo desde su panel.")


# ---------------------------------------------------------------- prioridad (Windows)
def boost_process_priority() -> None:
    """Prioridad "superior a la normal": cuando la PC está ocupada, Windows atiende
    antes a Winter Ecos y el audio no se entrecorta. No es "tiempo real" (eso podría
    congelar el sistema si algo falla), solo un escalón por encima de los demás."""
    if sys.platform != "win32" or psutil is None:
        return
    try:
        psutil.Process().nice(psutil.ABOVE_NORMAL_PRIORITY_CLASS)
        log.info("Prioridad del proceso: superior a la normal")
    except (psutil.Error, OSError) as exc:
        log.warning("No se pudo subir la prioridad del proceso: %s", exc)


def register_pro_audio_thread():
    """Registra el hilo actual en MMCSS ("Pro Audio"), el servicio de Windows que
    garantiza tiempo de CPU a los programas de audio. Devuelve un handle para revertirlo."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        avrt = ctypes.WinDLL("avrt")
        avrt.AvSetMmThreadCharacteristicsW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
        avrt.AvSetMmThreadCharacteristicsW.restype = ctypes.c_void_p
        task_index = ctypes.c_ulong(0)
        handle = avrt.AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(task_index))
        if handle:
            log.info("Hilo de captura registrado en MMCSS (Pro Audio)")
            return handle
        log.warning("MMCSS rechazó el registro del hilo de captura (error %s)", ctypes.get_last_error())
    except (OSError, AttributeError) as exc:
        log.warning("MMCSS no disponible: %s", exc)
    return None


def unregister_pro_audio_thread(handle) -> None:
    if handle:
        import ctypes
        with suppress(OSError, AttributeError):
            ctypes.WinDLL("avrt").AvRevertMmThreadCharacteristics(ctypes.c_void_p(handle))


# ---------------------------------------------------------------- utilidades
def new_pin() -> str:
    return f"{secrets.randbelow(10_000):04d}"


def wav_header() -> bytes:
    """Cabecera WAV con tamaño 'infinito': el navegador la reproduce como flujo en vivo."""
    byte_rate = SAMPLE_RATE * CHANNELS * BITS // 8
    block_align = CHANNELS * BITS // 8
    unknown = 0xFFFFFFFF
    return (b"RIFF" + struct.pack("<I", unknown) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, CHANNELS, SAMPLE_RATE,
                                    byte_rate, block_align, BITS)
            + b"data" + struct.pack("<I", unknown))


def push_latest(queue: asyncio.Queue, item) -> None:
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(item)


def take_batch(first, queue: asyncio.Queue, limit: int = 25):
    """Une el paquete recibido con los que ya esperan en la cola: tras un atasco se
    envía una sola vez en lugar de 25 envíos pequeños. En régimen normal no cambia nada.
    Devuelve (datos, sentinela_encontrada)."""
    if queue.empty():
        return first, False
    parts = [first]
    while len(parts) < limit and not queue.empty():
        item = queue.get_nowait()
        if item is None:
            return b"".join(parts), True
        parts.append(item)
    return b"".join(parts), False


def drain(queue: asyncio.Queue) -> None:
    while not queue.empty():
        queue.get_nowait()


def default_route_ip() -> str | None:
    """IP de la interfaz por la que sale el tráfico (el connect UDP no envía nada)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


_ip_cache: tuple[float, list[dict]] = (0.0, [])


def ip_candidates() -> list[dict]:
    """Igual que _scan_ip_candidates, pero con caché de 5 s: el panel pregunta cada segundo
    y los adaptadores de red casi nunca cambian."""
    global _ip_cache
    now = time.monotonic()
    if now - _ip_cache[0] > 5:
        _ip_cache = (now, _scan_ip_candidates())
    return _ip_cache[1]


def _scan_ip_candidates() -> list[dict]:
    """IPs IPv4 privadas de esta PC, la más probable primero."""
    found: dict[str, str] = {}
    if psutil is not None:
        for name, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family == socket.AF_INET:
                    found.setdefault(addr.address, name)
    else:
        with suppress(OSError):
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                found.setdefault(info[4][0], "Adaptador")
    route = default_route_ip()
    if route:
        found.setdefault(route, "Adaptador")

    result = []
    for ip, name in found.items():
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback or addr.is_link_local or not addr.is_private:
            continue                                   # 127.x, 169.254.x (sin DHCP) o públicas
        virtual = any(hint in name.lower() for hint in VIRTUAL_HINTS)
        result.append({"ip": ip, "name": name, "virtual": virtual, "route": ip == route})
    result.sort(key=lambda c: (not c["route"], c["virtual"], c["ip"]))
    return result


def bind_socket(start: int) -> socket.socket:
    """Abre el primer puerto libre desde `start`. Se entrega el socket ya abierto a uvicorn:
    así nadie puede ocupar el puerto entre la comprobación y el arranque."""
    for port in range(start, start + PORT_ATTEMPTS):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":    # en Windows, SO_REUSEADDR permitiría "robar" el puerto
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))
            sock.listen(128)
            sock.setblocking(False)
            return sock
        except OSError:
            sock.close()
            log.warning("Puerto %s ocupado, probando el siguiente", port)
    fatal(f"No hay puertos libres entre {start} y {start + PORT_ATTEMPTS - 1}.\n"
          "Cierra otros programas o cambia el puerto en config.toml.")


# ---------------------------------------------------------------- visualizador
class Spectrum:
    """Convierte audio en VIZ_BANDS niveles 0-255 en escala logarítmica de frecuencia.

    Guarda los paquetes tal cual y solo los procesa cada VIZ_EVERY. El ahorro grande
    está fuera de esta clase: no se llama si ningún oyente mira el visualizador.
    """

    def __init__(self) -> None:
        self.size = FRAMES_PER_CHUNK * VIZ_EVERY
        self.window = np.hanning(self.size)
        self.pending: list[bytes] = []
        bin_hz = SAMPLE_RATE / self.size
        edges = np.geomspace(40, 16_000, VIZ_BANDS + 1) / bin_hz
        self.bands = [(int(lo), max(int(lo) + 1, int(np.ceil(hi))))
                      for lo, hi in zip(edges[:-1], edges[1:])]

    def reset(self) -> None:
        self.pending.clear()

    def feed(self, chunk: bytes) -> bytes | None:
        self.pending.append(chunk)
        if len(self.pending) < VIZ_EVERY:
            return None
        samples = np.frombuffer(b"".join(self.pending), dtype="<i2").reshape(-1, CHANNELS)
        self.pending.clear()
        signal = samples.mean(axis=1) / 32768.0
        magnitude = np.abs(np.fft.rfft(signal * self.window)) * 2 / self.window.sum()
        levels = np.array([magnitude[lo:hi].max() for lo, hi in self.bands])
        db = 20 * np.log10(levels + 1e-9)
        lo_db, hi_db = VIZ_DB_RANGE
        scaled = np.clip((db - lo_db) / (hi_db - lo_db), 0, 1) * 255
        return scaled.astype(np.uint8).tobytes()


# ---------------------------------------------------------------- modelo
@dataclass(eq=False)
class Listener:
    ip: str
    name: str | None = None
    device: str = ""
    id: str = field(default_factory=lambda: secrets.token_hex(3))
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    since: datetime = field(default_factory=datetime.now)
    mode: Mode = "music"
    close_code: int | None = None
    control: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=50))
    audio: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=STREAM_QUEUE))
    live: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=LIVE_QUEUE))
    # "Generaciones": si llega una conexión nueva del mismo tipo, la anterior se retira
    ws_gen: int = 0
    stream_gen: int = 0
    live_gen: int = 0
    ws_connected: bool = False
    stream_connected: bool = False
    live_connected: bool = False
    wants_viz: bool = True
    last_seen: float = field(default_factory=time.monotonic)

    @property
    def label(self) -> str:
        return f"{self.name} ({self.ip})" if self.name else self.ip

    @property
    def has_audio(self) -> bool:
        return self.stream_connected or self.live_connected

    def close(self, code: int) -> None:
        self.close_code = code
        for queue in (self.control, self.audio, self.live):
            push_latest(queue, None)       # sentinela: despierta a quien espera en la cola


@dataclass
class CaptureHealth:
    device: str | None = None
    error: str | None = None
    error_kind: str | None = None       # "no_device" (no hay salida de audio) o "error" (otro fallo)
    retries: int = 0
    last_chunk: float = 0.0
    outputs: list = field(default_factory=list)   # [{"id", "name"}] salidas de audio de Windows


class Broadcaster:
    """Estado de la transmisión y reparto de audio.

    Regla de concurrencia: todo lo que modifica este objeto se ejecuta en el
    hilo del event loop. El hilo de captura solo llama a publish() y report(),
    que delegan con call_soon_threadsafe. Por eso no hacen falta locks.
    """

    def __init__(self) -> None:
        self.listeners: dict[str, Listener] = {}
        self.tombstones: dict[str, tuple[int, float]] = {}
        self.state: State = "live"
        self.pin = new_pin()
        self.capture = CaptureHealth()
        self.spectrum = Spectrum()
        self.last_signal: str | None = None
        self.host_ip: str | None = None       # IP elegida en el panel (None = automática)
        # Salida a capturar elegida en el panel (None = la predeterminada de Windows).
        # Solo la escribe el event loop; el hilo de captura solo la lee (lectura atómica).
        self.preferred_output: str | None = None
        self.loop: asyncio.AbstractEventLoop | None = None

    # --- llamados desde el hilo de captura
    def publish(self, chunk: bytes) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._fan_out, chunk)

    def report(self, **changes) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._apply_report, changes)

    def _apply_report(self, changes: dict) -> None:
        for name, value in changes.items():
            setattr(self.capture, name, value)

    # --- reparto (event loop)
    def _fan_out(self, chunk: bytes) -> None:
        self.capture.last_chunk = time.monotonic()
        if self.state != "live":
            return
        # El espectro solo se calcula si algún oyente está mirando el visualizador.
        if any(l.ws_connected and l.wants_viz for l in self.listeners.values()):
            frame = self.spectrum.feed(chunk)
        else:
            frame = None
            self.spectrum.reset()
        for listener in self.listeners.values():
            if listener.stream_connected:
                push_latest(listener.audio, chunk)
            if listener.live_connected:
                push_latest(listener.live, chunk)
            if (frame is not None and listener.ws_connected and listener.wants_viz
                    and listener.control.qsize() < 4):
                listener.control.put_nowait(frame)

    def broadcast(self, message: dict) -> None:
        text = json.dumps(message)
        for listener in self.listeners.values():
            push_latest(listener.control, text)

    # --- sesiones
    def by_token(self, token: str) -> Listener | None:
        return next((l for l in self.listeners.values()
                     if secrets.compare_digest(l.token, token)), None)

    def remove(self, listener: Listener, code: int) -> None:
        if self.listeners.pop(listener.id, None) is None:
            return
        listener.close(code)
        self.tombstones[listener.token] = (code, time.monotonic())
        log.info("[-] %s fuera: %s (%d/%d)", listener.label, CLOSE_REASONS.get(code, code),
                 len(self.listeners), MAX_LISTENERS)

    def kick(self, listener_id: str, code: int = 4004) -> bool:
        listener = self.listeners.get(listener_id)
        if listener is None:
            return False
        self.remove(listener, code)
        return True

    def close_all(self, code: int) -> None:
        for listener in list(self.listeners.values()):
            self.remove(listener, code)

    def maintain(self) -> None:
        now = time.monotonic()
        for listener in list(self.listeners.values()):
            idle = not (listener.ws_connected or listener.has_audio)
            if idle and now - listener.last_seen > SESSION_GRACE:
                self.remove(listener, 4006)
        self.tombstones = {t: v for t, v in self.tombstones.items() if now - v[1] < TOMBSTONE_TTL}
        signal = self.capture_status()["status"]
        if signal != self.last_signal:
            self.last_signal = signal
            self.broadcast({"signal": signal})

    # --- control (panel)
    def set_state(self, state: State) -> None:
        if state == self.state:
            return
        if self.state == "stopped" and state == "live":
            self.pin = new_pin()
        self.state = state
        log.info("Transmisión: %s", state)
        if state == "stopped":
            self.close_all(4003)
        else:
            self.broadcast({"state": state})

    def capture_status(self) -> dict:
        c = self.capture
        if c.error:
            status = "error"
        elif time.monotonic() - c.last_chunk > NO_SIGNAL_AFTER:
            status = "no_signal"
        else:
            status = "ok"
        return {"status": status, "device": c.device, "error": c.error, "retries": c.retries,
                "kind": c.error_kind, "outputs": c.outputs, "preferred": self.preferred_output,
                "help_url": VIRTUAL_CABLE_URL if c.error_kind == "no_device" else None}

    def current_ip(self, candidates: list[dict] | None = None) -> str:
        candidates = ip_candidates() if candidates is None else candidates
        ips = [c["ip"] for c in candidates]
        if self.host_ip in ips:
            return self.host_ip
        return ips[0] if ips else "127.0.0.1"   # si la IP elegida desapareció, se vuelve a la mejor


broadcaster = Broadcaster()
CONFIG_PATH: Path | None = None
uvicorn_server: uvicorn.Server | None = None     # para poder cerrarlo desde el panel


class AttemptLimiter:
    """Bloquea temporalmente a una IP que falla el PIN demasiadas veces (solo event loop)."""

    def __init__(self, max_failures: int, window: float, lockout: float) -> None:
        self.max_failures = max_failures
        self.window = window
        self.lockout = lockout
        self._failures: dict[str, list[float]] = {}
        self._blocked_until: dict[str, float] = {}

    def retry_after(self, ip: str) -> float:
        remaining = self._blocked_until.get(ip, 0.0) - time.monotonic()
        if remaining <= 0:
            self._blocked_until.pop(ip, None)
            return 0.0
        return remaining

    def fail(self, ip: str) -> None:
        now = time.monotonic()
        recent = [t for t in self._failures.get(ip, []) if now - t < self.window]
        recent.append(now)
        if len(recent) >= self.max_failures:
            self._blocked_until[ip] = now + self.lockout
            self._failures.pop(ip, None)
            log.warning("[seguridad] %s bloqueada %.0f s por fallar el PIN", ip, self.lockout)
        else:
            self._failures[ip] = recent

    def success(self, ip: str) -> None:
        self._failures.pop(ip, None)


pin_limiter = AttemptLimiter(PIN_MAX_FAILURES, PIN_WINDOW, PIN_LOCKOUT)


# ---------------------------------------------------------------- fuentes de audio
def to_pcm16(frames: np.ndarray) -> bytes:
    """float en [-1, 1] -> int16 intercalado. Opera en el mismo arreglo (sin copias extra)."""
    np.clip(frames, -1.0, 1.0, out=frames)
    np.multiply(frames, 32767, out=frames)
    return frames.astype("<i2").tobytes()


# Contrato de toda fuente: source(publish, report, stop).
class NoOutputDevice(RuntimeError):
    """Windows no tiene ninguna salida de audio activa: no hay nada que capturar."""


def list_outputs(sc) -> list:
    try:
        return list(sc.all_speakers())
    except Exception:                       # p. ej. el servicio de audio de Windows reiniciándose
        return []


def default_output(sc):
    """La salida predeterminada de Windows, o None si no hay (error 0x80070490)."""
    try:
        return sc.default_speaker()
    except Exception:
        return None


def pick_output(sc, outputs: list, preferred: str | None):
    """Salida a capturar: la elegida en el panel si sigue existiendo; si no, la
    predeterminada; y si Windows no tiene predeterminada, la primera disponible."""
    if preferred:
        for speaker in outputs:
            if speaker.id == preferred:
                return speaker
    default = default_output(sc)
    if default is not None and any(s.id == default.id for s in outputs):
        return default
    return outputs[0] if outputs else None


def capture_loopback(publish, report, stop: threading.Event, hub=None) -> None:
    # Se importa dentro del hilo: soundcard inicializa COM de Windows en el hilo que lo importa.
    import soundcard as sc

    preferred = hub.preferred_output if hub else None
    outputs = list_outputs(sc)
    report(outputs=[{"id": s.id, "name": s.name} for s in outputs])
    speaker = pick_output(sc, outputs, preferred)
    if speaker is None:
        raise NoOutputDevice("Esta PC no tiene ninguna salida de audio activa")

    try:   # por id es exacto (dos salidas pueden llamarse igual); el nombre queda de respaldo
        loopback = sc.get_microphone(id=str(speaker.id), include_loopback=True)
    except IndexError:
        loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
    with loopback.recorder(samplerate=SAMPLE_RATE, channels=CHANNELS,
                           blocksize=FRAMES_PER_CHUNK) as rec:
        log.info("[captura] Dispositivo: %s", speaker.name)
        report(device=speaker.name, error=None, error_kind=None)
        known = {s.id for s in outputs}
        chunks = 0
        while not stop.is_set():
            publish(to_pcm16(rec.record(numframes=FRAMES_PER_CHUNK)))
            chunks += 1
            if chunks % DEVICE_CHECK_EVERY:
                continue
            # Cada ~1 s: ¿cambiaron las salidas, la elección del panel o la predeterminada?
            outputs = list_outputs(sc)
            if {s.id for s in outputs} != known:
                known = {s.id for s in outputs}
                report(outputs=[{"id": s.id, "name": s.name} for s in outputs])
                log.info("[captura] Cambió la lista de salidas de audio (%d)", len(outputs))
            current_pref = hub.preferred_output if hub else None
            if current_pref != preferred:
                log.info("[captura] Se eligió otra salida en el panel")
                return
            target = pick_output(sc, outputs, preferred)
            if target is None or target.id != speaker.id:
                log.info("[captura] Cambió la salida a capturar")
                return


def capture_test_tone(publish, report, stop: threading.Event) -> None:
    """Tono que barre de 110 a 1760 Hz y late en volumen: sirve para ver el visualizador."""
    report(device="Tono de prueba", error=None)
    t = 0
    phase = 0.0
    next_tick = time.perf_counter()
    while not stop.is_set():
        n = np.arange(t, t + FRAMES_PER_CHUNK) / SAMPLE_RATE
        freq = 110 * 2 ** (4 * (0.5 + 0.5 * np.sin(2 * np.pi * n / 8)))
        phases = phase + 2 * np.pi * np.cumsum(freq) / SAMPLE_RATE
        phase = phases[-1] % (2 * np.pi)
        envelope = 0.12 + 0.1 * np.abs(np.sin(2 * np.pi * 1.5 * n))
        wave = envelope * np.sin(phases)
        publish(to_pcm16(np.column_stack([wave, wave])))
        t += FRAMES_PER_CHUNK
        next_tick += CHUNK_SECONDS
        time.sleep(max(0.0, next_tick - time.perf_counter()))


def supervise(source, hub: Broadcaster, stop: threading.Event) -> None:
    """Mantiene viva la captura: reinicia la fuente si termina y reintenta si falla."""
    mmcss = register_pro_audio_thread()       # este hilo es el que más necesita la CPU a tiempo
    try:
        _supervise(source, hub, stop)
    finally:
        unregister_pro_audio_thread(mmcss)


def _supervise(source, hub: Broadcaster, stop: threading.Event) -> None:
    delay = RETRY_MIN
    failures = 0
    while not stop.is_set():
        started = time.monotonic()
        kind = None
        try:
            if source is capture_loopback:
                source(hub.publish, hub.report, stop, hub)
            else:
                source(hub.publish, hub.report, stop)
            error = None
        except NoOutputDevice as exc:
            error, kind = str(exc), "no_device"
            if failures == 0:                       # una sola vez: no llenar el registro
                log.warning("[captura] %s. Esperando a que aparezca una.", exc)
        except Exception as exc:   # frontera del supervisor: aquí sí se captura todo
            error, kind = f"{type(exc).__name__}: {exc}", "error"
            if "0x80070490" in error:               # "elemento no encontrado": el dispositivo desapareció
                kind = "no_device"
            log.exception("[captura] La fuente falló")
        if stop.is_set():
            break
        if time.monotonic() - started > HEALTHY_RUN:
            delay, failures = RETRY_MIN, 0
        if error is None:
            continue
        failures += 1
        if kind == "no_device":
            delay = RETRY_NO_DEVICE                 # revisar seguido: se resuelve instalando o conectando algo
        else:
            log.warning("[captura] Reintento #%d en %.0f s", failures, delay)
        hub.report(device=None, error=error, error_kind=kind, retries=failures)
        stop.wait(delay)
        if kind != "no_device":
            delay = min(delay * 2, RETRY_MAX)


# ---------------------------------------------------------------- seguridad del panel
def listen_url(ip: str | None = None) -> str:
    return f"http://{ip or broadcaster.current_ip()}:{PORT}/?pin={broadcaster.pin}"


def is_local_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "http" and parts.hostname in LOCAL_NAMES and parts.port == PORT
    except ValueError:
        return False


def only_host(request: Request) -> None:
    """Dependencia del panel. Tres capas, cada una contra un ataque distinto:

    1. IP de origen local       -> nadie de la red puede usar el panel.
    2. Cabecera Host local      -> bloquea DNS rebinding.
    3. Origin local en POST     -> bloquea CSRF.
    """
    if request.client is None or request.client.host not in LOCALHOST:
        raise HTTPException(403, "El panel solo está disponible en la PC anfitriona.")
    if not is_local_url(f"http://{request.headers.get('host', '')}"):
        raise HTTPException(403, "Host no permitido.")
    if request.method not in ("GET", "HEAD"):
        if not is_local_url(request.headers.get("origin", "")):
            raise HTTPException(403, "Origen no permitido.")


def origin_ok(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    return not origin or urlsplit(origin).netloc == ws.headers.get("host")


# ---------------------------------------------------------------- panel del anfitrión
admin = APIRouter(dependencies=[Depends(only_host)])   # TODA ruta aquí queda protegida


@admin.get("/admin")
async def admin_page():
    return FileResponse(STATIC / "admin.html")


@admin.get("/api/status")
async def status():
    candidates = ip_candidates()
    ip = broadcaster.current_ip(candidates)
    return {
        "state": broadcaster.state,
        "pin": broadcaster.pin,
        "url": listen_url(ip),
        "ip": ip,
        "ips": candidates,
        "port": PORT,
        "max": MAX_LISTENERS,
        "config": str(CONFIG_PATH) if CONFIG_PATH else None,
        "capture": broadcaster.capture_status(),
        "listeners": [
            {"id": l.id, "ip": l.ip, "name": l.name, "device": l.device,
             "since": l.since.strftime("%H:%M:%S"), "mode": l.mode,
             "audio": l.has_audio, "live": l.live_connected, "control": l.ws_connected}
            for l in broadcaster.listeners.values()
        ],
    }


@admin.post("/api/state/{state}")
async def change_state(state: State):
    broadcaster.set_state(state)
    return {"state": broadcaster.state}


@admin.post("/api/kick/{listener_id}")
async def kick(listener_id: str):
    if not broadcaster.kick(listener_id):
        raise HTTPException(404, "Ese oyente ya no está conectado.")
    return {"ok": True}


@admin.post("/api/ip/{ip}")
async def choose_ip(ip: str):
    if ip != "auto" and ip not in {c["ip"] for c in ip_candidates()}:
        raise HTTPException(400, "Esa IP no pertenece a esta PC.")   # nunca se acepta una IP arbitraria
    broadcaster.host_ip = None if ip == "auto" else ip
    log.info("IP para oyentes: %s", broadcaster.host_ip or "automática")
    return {"ip": broadcaster.current_ip()}


@admin.post("/api/output")
async def choose_output(request: Request):
    """Elegir qué salida de audio capturar. El id va en el cuerpo (contiene llaves y puntos)."""
    try:
        body = await request.json()
        output_id = body.get("id") if isinstance(body, dict) else None
    except ValueError:
        output_id = None
    if output_id != "auto" and output_id not in {o["id"] for o in broadcaster.capture.outputs}:
        raise HTTPException(400, "Esa salida de audio no existe en esta PC.")   # lista blanca
    broadcaster.preferred_output = None if output_id == "auto" else output_id
    log.info("Salida a capturar: %s", output_id)
    return {"ok": True}


@admin.post("/api/shutdown")
async def shutdown():
    log.info("Cierre solicitado desde el panel")
    broadcaster.close_all(4008)                  # avisar a los oyentes antes de salir
    if uvicorn_server is not None:
        asyncio.get_running_loop().call_later(0.5, setattr, uvicorn_server, "should_exit", True)
    return {"ok": True}


@admin.get("/api/qr.svg")
async def qr_svg():
    img = qrcode.make(listen_url(), image_factory=qrcode.image.svg.SvgPathImage, box_size=10)
    buffer = io.BytesIO()
    img.save(buffer)
    return Response(buffer.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- app
def create_app(source, open_browser: bool) -> FastAPI:
    stop = threading.Event()

    async def maintenance() -> None:
        while True:
            await asyncio.sleep(TICK)
            broadcaster.maintain()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        loop = asyncio.get_running_loop()
        broadcaster.loop = loop
        threading.Thread(target=supervise, args=(source, broadcaster, stop),
                         daemon=True, name="captura").start()
        task = asyncio.create_task(maintenance())
        if open_browser:
            loop.call_later(0.5, webbrowser.open, f"http://localhost:{PORT}/admin")
        yield
        stop.set()
        task.cancel()

    app = FastAPI(lifespan=lifespan)
    app.include_router(admin)
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/")
    async def listen_page():
        return FileResponse(STATIC / "listen.html")

    # ------------------------------------------------ modo Música (HTTP)
    @app.get("/stream")
    async def stream(t: str = ""):
        listener = broadcaster.by_token(t) if t else None
        if listener is None:
            raise HTTPException(403, "Sesión no válida.")
        listener.stream_gen += 1
        gen = listener.stream_gen
        listener.stream_connected = True
        drain(listener.audio)

        async def body():
            try:
                yield wav_header()
                while listener.stream_gen == gen and listener.close_code is None:
                    try:
                        item = await asyncio.wait_for(listener.audio.get(), SILENCE_AFTER)
                    except TimeoutError:
                        item = SILENCE
                    if item is None:
                        break
                    data, ended = take_batch(item, listener.audio)
                    yield data
                    if ended:
                        break
            finally:
                if listener.stream_gen == gen:
                    listener.stream_connected = False
                    listener.last_seen = time.monotonic()

        return StreamingResponse(body(), media_type="audio/wav", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    # ------------------------------------------------ modo Video (WebSocket de audio)
    @app.websocket("/live")
    async def live(ws: WebSocket, t: str = ""):
        await ws.accept()
        if not origin_ok(ws):
            return await ws.close(code=1008, reason="Origen no permitido")
        listener = broadcaster.by_token(t) if t else None
        if listener is None:
            code, _ = broadcaster.tombstones.get(t, (4006, 0.0))
            return await ws.close(code=code, reason=CLOSE_REASONS[code])
        listener.live_gen += 1
        gen = listener.live_gen
        listener.live_connected = True
        drain(listener.live)
        try:
            while listener.live_gen == gen and listener.close_code is None:
                item = await listener.live.get()
                if item is None:
                    break
                data, ended = take_batch(item, listener.live)
                await ws.send_bytes(data)
                if ended:
                    break
            if listener.close_code is not None:
                await ws.close(code=listener.close_code, reason=CLOSE_REASONS[listener.close_code])
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass
        finally:
            if listener.live_gen == gen:
                listener.live_connected = False
                listener.last_seen = time.monotonic()

    @app.post("/leave")
    async def leave(request: Request):
        token = (await request.body()).decode(errors="ignore")[:64]
        listener = broadcaster.by_token(token) if token else None
        if listener is not None:
            broadcaster.remove(listener, 4006)
        return Response(status_code=204)

    # ------------------------------------------------ control (WebSocket)
    @app.websocket("/ws")
    async def ws_control(ws: WebSocket, pin: str = "", t: str = "", name: str = ""):
        await ws.accept()

        async def reject(code: int, reason: str | None = None) -> None:
            await ws.close(code=code, reason=reason or CLOSE_REASONS[code])

        ip = ws.client.host if ws.client else "?"
        if not origin_ok(ws):
            return await reject(1008, "Origen no permitido")

        if t:
            listener = broadcaster.by_token(t)
            if listener is None:
                code, _ = broadcaster.tombstones.get(t, (4006, 0.0))
                return await reject(code)
        else:
            if broadcaster.state == "stopped":
                return await reject(4003)
            if wait := pin_limiter.retry_after(ip):
                return await reject(4005, f"Demasiados intentos. Espera {wait:.0f} s.")
            if not secrets.compare_digest(pin.encode(), broadcaster.pin.encode()):
                pin_limiter.fail(ip)
                return await reject(4001)
            pin_limiter.success(ip)
            if len(broadcaster.listeners) >= MAX_LISTENERS:
                return await reject(4002)
            listener = Listener(ip=ip, name=clean_name(name[:200]),
                                device=describe_device(ws.headers.get("user-agent", "")))
            broadcaster.listeners[listener.id] = listener
            log.info("[+] %s conectado · %s (%d/%d)", listener.label, listener.device,
                     len(broadcaster.listeners), MAX_LISTENERS)

        listener.ws_gen += 1
        gen = listener.ws_gen
        listener.ws_connected = True
        listener.wants_viz = True
        previous = listener.control
        listener.control = queue = asyncio.Queue(maxsize=50)
        push_latest(previous, None)

        async def sender() -> None:
            await ws.send_text(json.dumps({
                "token": listener.token,
                "state": broadcaster.state,
                "signal": broadcaster.capture_status()["status"],
                "sampleRate": SAMPLE_RATE, "channels": CHANNELS, "bits": BITS,
                "bands": VIZ_BANDS,
                "name": listener.name,
                "tuning": tuning(),
            }))
            while listener.ws_gen == gen:
                item = await queue.get()
                if item is None:
                    break
                if isinstance(item, bytes):
                    await ws.send_bytes(item)
                else:
                    await ws.send_text(item)

        async def receiver() -> None:
            while True:
                message = await ws.receive_json()
                if not isinstance(message, dict):
                    continue
                if isinstance(message.get("viz"), bool):
                    listener.wants_viz = message["viz"]
                if message.get("mode") in ("video", "music"):    # lista blanca de valores
                    listener.mode = message["mode"]

        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            with suppress(Exception):
                if listener.close_code is not None:
                    await reject(listener.close_code)
                elif listener.ws_gen != gen:
                    await ws.close(code=1000, reason="Reemplazada por una conexión nueva")
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(BaseException):
                    await task
            if listener.ws_gen == gen:
                listener.ws_connected = False
                listener.last_seen = time.monotonic()

    return app


def main() -> None:
    global PORT, uvicorn_server, CONFIG_PATH
    parser = argparse.ArgumentParser(description="Winter Ecos")
    parser.add_argument("--test-tone", action="store_true", help="emitir un tono de prueba")
    parser.add_argument("--no-browser", action="store_true", help="no abrir el panel")
    parser.add_argument("--port", type=int, help="puerto inicial (sobrescribe config.toml)")
    parser.add_argument("--max-listeners", type=int, help="máximo de oyentes (1 a 50)")
    parser.add_argument("--config", type=Path, help="ruta de un config.toml alternativo")
    parser.add_argument("--version", action="version", version=f"Winter Ecos {APP_VERSION}")
    args = parser.parse_args()

    log_path = setup_logging()
    if not acquire_single_instance():
        open_running_panel()
        return
    CONFIG_PATH = args.config or log_dir() / "config.toml"
    settings = load_settings(CONFIG_PATH)
    if args.port is not None:
        settings.port = args.port
    if args.max_listeners is not None:
        if 1 <= args.max_listeners <= 50:
            settings.max_listeners = args.max_listeners
        else:
            log.warning("--max-listeners %s fuera de rango (1 a 50): se ignora", args.max_listeners)
    if args.no_browser:
        settings.open_browser = False
    apply_settings(settings)
    for page in ("listen.html", "admin.html", "assets/theme.css"):
        if not (STATIC / page).is_file():
            fatal(f"Falta el archivo {STATIC / page}.\nReinstala Winter Ecos.")

    boost_process_priority()
    sock = bind_socket(settings.port)
    PORT = sock.getsockname()[1]
    source = capture_test_tone if args.test_tone else capture_loopback

    log.info("=" * 50)
    log.info("Winter Ecos %s iniciado%s", APP_VERSION, " (empaquetado)" if FROZEN else "")
    log.info("Panel:    http://localhost:%d/admin", PORT)
    log.info("Oyentes:  %s", listen_url())
    log.info("Registros: %s", log_path)
    log.info("Configuración: %s | máx. %d oyentes | reservas: música %.1f s, video %.1f s",
             CONFIG_PATH, MAX_LISTENERS, settings.music_reserve, settings.video_reserve)
    log.info("=" * 50)

    config = uvicorn.Config(
        create_app(source, settings.open_browser),
        log_config=None,              # uvicorn usa nuestro logging (no toca sys.stderr)
        ws_per_message_deflate=False, # comprimir PCM casi no reduce bytes y gasta mucha CPU
        timeout_graceful_shutdown=3,  # los flujos de audio no deben bloquear el cierre
    )
    uvicorn_server = uvicorn.Server(config)
    instance_file().write_text(json.dumps({"port": PORT, "pid": os.getpid()}), encoding="utf-8")
    try:
        uvicorn_server.run(sockets=[sock])
    finally:
        with suppress(OSError):
            instance_file().unlink()
    log.info("Winter Ecos cerrado")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:                       # último recurso: que el usuario sepa qué pasó
        log.exception("Error inesperado")
        show_error(f"Winter Ecos se cerró por un error inesperado.\n"
                   f"Detalles en: {log_dir() / 'winter-ecos.log'}")
        raise SystemExit(1)
