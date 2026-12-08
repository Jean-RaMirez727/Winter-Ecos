"""Winter Ecos v0.2 — transmite el audio de la PC a navegadores de la red local. (En Desarrollo)
Uso:
    python server.py               # captura el audio real de Windows (loopback)
    python server.py --test-tone   # tono de 440 Hz para probar la red
    python server.py --no-browser  # no abrir el panel automáticamente
"""

import argparse
import asyncio
import io
import json
import secrets
import socket
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

import numpy as np
import qrcode
import qrcode.image.svg
import uvicorn
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, Response

# ---------------------------------------------------------------- configuración
SAMPLE_RATE = 48_000
CHANNELS = 2
FRAMES_PER_CHUNK = 960  # 20 ms por paquete
MAX_LISTENERS = 10
QUEUE_SIZE = 25  # ~0.5 s de colchón por oyente
PORT = 8000
STATIC = Path(__file__).parent / "static"
LOCALHOST = {"127.0.0.1", "::1"}

State = Literal["live", "paused", "stopped"]

CLOSE_REASONS = {
    4001: "PIN incorrecto",
    4002: "Sala llena",
    4003: "Transmisión detenida",
    4004: "Expulsado por el anfitrión",
}


def new_pin() -> str:
    return f"{secrets.randbelow(10_000):04d}"


# ---------------------------------------------------------------- modelo
@dataclass(eq=False)  # eq=False: se compara por identidad, cada oyente es único
class Listener:
    ip: str
    id: str = field(default_factory=lambda: secrets.token_hex(3))
    since: datetime = field(default_factory=datetime.now)
    close_code: int | None = None
    queue: asyncio.Queue[bytes | str | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=QUEUE_SIZE)
    )

    def push(self, item: bytes | str | None) -> None:
        if self.queue.full():  # oyente lento: se descarta lo más viejo
            self.queue.get_nowait()
        self.queue.put_nowait(item)


class Broadcaster:
    """Estado de la transmisión y reparto de audio.

    Regla de concurrencia: todo lo que modifica este objeto se ejecuta en el
    hilo del event loop. El hilo de captura solo llama a publish(), que delega.
    Por eso no hacen falta locks.
    """

    def __init__(self) -> None:
        self.listeners: dict[str, Listener] = {}
        self.state: State = "live"
        self.pin = new_pin()
        self.loop: asyncio.AbstractEventLoop | None = None

    # --- audio (llamado desde el hilo de captura)
    def publish(self, chunk: bytes) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._fan_out, chunk)

    def _fan_out(self, chunk: bytes) -> None:
        if self.state != "live":
            return
        for listener in self.listeners.values():
            listener.push(chunk)

    # --- control (llamado desde el panel)
    def set_state(self, state: State) -> None:
        if state == self.state:
            return
        if self.state == "stopped" and state == "live":
            self.pin = new_pin()  # cada nueva sesión invalida el PIN anterior
        self.state = state
        if state == "stopped":
            for listener_id in list(self.listeners):
                self.kick(listener_id, 4003)
        else:
            message = json.dumps({"state": state})
            for listener in self.listeners.values():
                listener.push(message)

    def kick(self, listener_id: str, code: int = 4004) -> bool:
        listener = self.listeners.get(listener_id)
        if listener is None:
            return False
        listener.close_code = code
        listener.push(None)  # "sentinela": despierta al handler aunque no fluya audio
        return True


broadcaster = Broadcaster()


# ---------------------------------------------------------------- fuentes de audio
def to_pcm16(frames: np.ndarray) -> bytes:
    """float32 en [-1, 1] con forma (n, canales) -> bytes int16 little-endian intercalados."""
    return (np.clip(frames, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def capture_loopback(publish, stop: threading.Event) -> None:
    # Se importa dentro del hilo: soundcard inicializa COM de Windows en el hilo que lo importa.
    import soundcard as sc

    speaker = sc.default_speaker()
    loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
    print(f"[captura] Dispositivo: {speaker.name}")
    with loopback.recorder(
        samplerate=SAMPLE_RATE, channels=CHANNELS, blocksize=FRAMES_PER_CHUNK
    ) as rec:
        while not stop.is_set():
            publish(to_pcm16(rec.record(numframes=FRAMES_PER_CHUNK)))


def capture_test_tone(publish, stop: threading.Event) -> None:
    t = 0
    period = FRAMES_PER_CHUNK / SAMPLE_RATE
    next_tick = time.perf_counter()
    while not stop.is_set():
        n = np.arange(t, t + FRAMES_PER_CHUNK)
        wave = 0.2 * np.sin(2 * np.pi * 440 * n / SAMPLE_RATE)
        publish(to_pcm16(np.column_stack([wave, wave])))
        t += FRAMES_PER_CHUNK
        next_tick += period  # reloj absoluto: evita la deriva
        time.sleep(max(0.0, next_tick - time.perf_counter()))


# ---------------------------------------------------------------- utilidades
def lan_ip() -> str:
    """IP de esta PC en la red local (el connect UDP no envía nada, solo elige la interfaz)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def listen_url() -> str:
    return f"http://{lan_ip()}:{PORT}/?pin={broadcaster.pin}"


def only_host(request: Request) -> None:
    """Dependencia: el panel solo responde a la propia PC anfitriona."""
    if request.client is None or request.client.host not in LOCALHOST:
        raise HTTPException(403, "El panel solo está disponible en la PC anfitriona.")


# ---------------------------------------------------------------- panel del anfitrión
admin = APIRouter(dependencies=[Depends(only_host)])


@admin.get("/admin")
async def admin_page():
    return FileResponse(STATIC / "admin.html")


@admin.get("/api/status")
async def status():
    return {
        "state": broadcaster.state,
        "pin": broadcaster.pin,
        "url": listen_url(),
        "max": MAX_LISTENERS,
        "listeners": [
            {"id": l.id, "ip": l.ip, "since": l.since.strftime("%H:%M:%S")}
            for l in broadcaster.listeners.values()
        ],
    }


@admin.post("/api/state/{state}")
async def change_state(state: State):  # FastAPI valida el Literal: otro valor -> 422
    broadcaster.set_state(state)
    return {"state": broadcaster.state}


@admin.post("/api/kick/{listener_id}")
async def kick(listener_id: str):
    if not broadcaster.kick(listener_id):
        raise HTTPException(404, "Ese oyente ya no está conectado.")
    return {"ok": True}


@admin.get("/api/qr.svg")
async def qr_svg():
    img = qrcode.make(
        listen_url(), image_factory=qrcode.image.svg.SvgPathImage, box_size=10
    )
    buffer = io.BytesIO()
    img.save(buffer)
    return Response(
        buffer.getvalue(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-store"},
    )


# ---------------------------------------------------------------- app
def create_app(source, open_browser: bool) -> FastAPI:
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        loop = asyncio.get_running_loop()
        broadcaster.loop = loop
        threading.Thread(
            target=source, args=(broadcaster.publish, stop), daemon=True, name="captura"
        ).start()
        if open_browser:
            loop.call_later(0.5, webbrowser.open, f"http://localhost:{PORT}/admin")
        yield
        stop.set()

    app = FastAPI(lifespan=lifespan)
    app.include_router(admin)

    @app.get("/")
    async def listen_page():
        return FileResponse(STATIC / "listen.html")

    @app.websocket("/ws")
    async def ws_audio(ws: WebSocket, pin: str = ""):
        await ws.accept()  # se acepta primero para poder cerrar con un código que el cliente entienda

        async def reject(code: int) -> None:
            await ws.close(code=code, reason=CLOSE_REASONS[code])

        if broadcaster.state == "stopped":
            return await reject(4003)
        if not secrets.compare_digest(pin.encode(), broadcaster.pin.encode()):
            return await reject(4001)
        if len(broadcaster.listeners) >= MAX_LISTENERS:
            return await reject(4002)

        listener = Listener(ip=ws.client.host if ws.client else "?")
        broadcaster.listeners[listener.id] = listener
        print(
            f"[+] {listener.ip} conectado ({len(broadcaster.listeners)}/{MAX_LISTENERS})"
        )
        try:
            await ws.send_text(
                json.dumps(
                    {
                        "sampleRate": SAMPLE_RATE,
                        "channels": CHANNELS,
                        "state": broadcaster.state,
                    }
                )
            )
            while True:
                item = await listener.queue.get()
                if listener.close_code is not None:
                    await reject(listener.close_code)
                    break
                if isinstance(item, bytes):
                    await ws.send_bytes(item)
                elif isinstance(item, str):
                    await ws.send_text(item)
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass
        finally:
            broadcaster.listeners.pop(listener.id, None)
            print(
                f"[-] {listener.ip} desconectado ({len(broadcaster.listeners)}/{MAX_LISTENERS})"
            )

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Winter Ecos")
    parser.add_argument(
        "--test-tone", action="store_true", help="emitir un tono de prueba"
    )
    parser.add_argument("--no-browser", action="store_true", help="no abrir el panel")
    args = parser.parse_args()

    for page in ("listen.html", "admin.html"):
        if not (STATIC / page).is_file():
            raise SystemExit(f"Falta {STATIC / page}. Revisa la carpeta static/.")

    source = capture_test_tone if args.test_tone else capture_loopback
    print("=" * 50)
    print(f"  Panel:    http://localhost:{PORT}/admin")
    print(f"  Oyentes:  http://{lan_ip()}:{PORT}")
    print(f"  PIN:      {broadcaster.pin}")
    print("=" * 50)
    uvicorn.run(
        create_app(source, not args.no_browser),
        host="0.0.0.0",
        port=PORT,
        log_level="warning",
    )
