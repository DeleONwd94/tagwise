"""Escreve installer/version.txt (dados de versão que aparecem nas Propriedades do Tagwise.exe)."""
import sys
from pathlib import Path

v = sys.argv[1]
n = ", ".join((v.split(".") + ["0"] * 4)[:4])
Path(__file__).with_name("version.txt").write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({n}), prodvers=({n})),
  kids=[StringFileInfo([StringTable('041604B0', [
    StringStruct('CompanyName', 'Tagwise'),
    StringStruct('FileDescription', 'Tagwise - organizador de músicas'),
    StringStruct('FileVersion', '{v}'),
    StringStruct('ProductName', 'Tagwise'),
    StringStruct('ProductVersion', '{v}')])]),
    VarFileInfo([VarStruct('Translation', [1046, 1200])])]
)
""", encoding="utf-8")
