# Receta de PyInstaller para Winter Ecos.
# Uso (desde la carpeta del proyecto):  python -m PyInstaller packaging/winter_ecos.spec --noconfirm --clean
#
# Modo "carpeta" (onedir), no "un solo archivo" (onefile):
#   - arranca más rápido (no se descomprime en cada apertura),
#   - genera muchos menos falsos positivos en antivirus,
#   - el instalador (Inno Setup) convierte la carpeta en un único instalador para el usuario.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
PACKAGING = ROOT / "packaging"
WINDOWS = sys.platform == "win32"

datas = [(str(ROOT / "static"), "static")]
# soundcard lee en tiempo de ejecución sus cabeceras de cffi (*.py.h): sin esto, la captura falla.
datas += collect_data_files("soundcard")

# uvicorn y websockets cargan algunos módulos por nombre (no con import directo).
hiddenimports = collect_submodules("uvicorn") + collect_submodules("websockets")

a = Analysis(
    [str(ROOT / "server.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "PIL", "cairocffi", "IPython", "pytest", "playwright"],
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="WinterEcos",
    console=False,                       # sin ventana negra: todo se maneja desde el panel web
    icon=str(PACKAGING / "winter-ecos.ico") if WINDOWS else None,
    version=str(PACKAGING / "version_info.txt") if WINDOWS else None,
    upx=False,                           # UPX aumenta los falsos positivos de antivirus
)

coll = COLLECT(exe, a.binaries, a.datas, name="WinterEcos", upx=False)
