# -*- mode: python ; coding: utf-8 -*-
"""Windows x64 portable executable. Build in the desktop-only environment."""
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo,
    VarStruct, VSVersionInfo,
)

root = Path(SPECPATH)
system32 = os.path.join(os.environ["SystemRoot"], "System32")
os.environ["PATH"] = os.pathsep.join((system32, os.environ.get("PATH", "")))
version = (root / "VERSION").read_text(encoding="ascii").strip()
numeric_version = (*map(int, version.split(".")), 0)
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numeric_version, prodvers=numeric_version, mask=0x3F,
                      flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", "Limitime"),
            StringStruct("FileDescription", "KeanOmniscient"),
            StringStruct("FileVersion", version),
            StringStruct("OriginalFilename", "KeanOmniscient.exe"),
            StringStruct("ProductName", "KeanOmniscient"),
            StringStruct("ProductVersion", version),
        ])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

icon = root / "assets" / "logo.ico"
resources = [
    (str(icon), "keanomniscient/desktop"),
    ("VERSION", "."),
    ("LICENSE", "licenses"),
    ("DISCLAIMER.txt", "."),
    (str(Path(sys.base_prefix) / "LICENSE.txt"), "licenses"),
]
for package in ("PyQt6-Fluent-Widgets", "PyQt6-Frameless-Window", "PyQt6", "PyQt6-Qt6",
                "requests", "platformdirs"):
    resources.extend(copy_metadata(package, recursive=True))
resources.extend(copy_metadata("PyInstaller"))

a = Analysis(
    ["desktop.py"],
    datas=resources,
    excludes=[
        "textual", "PySide6", "PyQt5", "selenium",
        "numpy", "scipy", "PIL", "colorthief", "matplotlib",
        "cryptography", "cffi", "pythonnet", "clr_loader",
        "pytest", "_pytest", "pluggy", "pygments", "psutil", "jinja2", "markupsafe",
        "dateutil", "h2", "hpack", "hyperframe", "defusedxml", "olefile", "pyparsing",
        "kiwisolver", "contourpy", "pyreadline3", "colorama", "iniconfig", "exceptiongroup",
    ],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas,
    name="KeanOmniscient", console=False, icon=str(icon),
    version=version_info, debug=False, strip=False, upx=False,
)
