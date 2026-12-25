# PyInstaller: gera dist\Tagwise\Tagwise.exe (pasta, abre mais rápido que arquivo único)
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

ROOT = SPECPATH + "\\.."

a = Analysis(
    [ROOT + "\\tagwise.py"],
    pathex=[ROOT],
    datas=[(ROOT + "\\mlo\\templates", "mlo\\templates"), (ROOT + "\\mlo\\static", "mlo\\static"),
           (ROOT + "\\mlo\\locales", "mlo\\locales")],
    # fpcalc (Chromaprint + FFmpeg) para reconhecer pelo som; libsndfile para checar a qualidade
    binaries=[(ROOT + "\\tools\\fpcalc.exe", ".")] + collect_dynamic_libs("_soundfile_data", "_soundfile_data"),
    hiddenimports=collect_submodules("uvicorn") + ["multipart", "python_multipart", "_soundfile_data"],
    excludes=["pytest", "tkinter", "PIL"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Tagwise", console=False,
          icon=SPECPATH + "\\tagwise.ico", version=SPECPATH + "\\version.txt")
coll = COLLECT(exe, a.binaries, a.datas, name="Tagwise")
