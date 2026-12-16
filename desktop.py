"""Windowed entry point for the portable Windows build."""
import os
from pathlib import Path
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme

from keanomniscient.desktop import window
from omniscient import default_db


def database_path():
    if getattr(sys, "frozen", False) and not os.environ.get("KEANOMNISCIENT_DB"):
        # The executable in a checkout shares the source monitor's database.
        # Neither the working directory nor the one-file extraction dir is data.
        folder = Path(sys.executable).resolve().parent
        root = folder.parent if folder.name.lower() == "dist" else folder
        if (root / "pyproject.toml").is_file() and (root / "keanomniscient").is_dir():
            return root / "data" / "observations.sqlite3"
    return default_db().resolve()


def main():
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("KeanOmniscient.Desktop")
    app = QApplication(sys.argv)
    app.setApplicationName("KeanOmniscient")
    app.setWindowIcon(QIcon(str(Path(window.__file__).with_name("ko.ico"))))
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    setTheme(Theme.DARK, save=False)
    screen = window.MonitorWindow(database_path())
    screen.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
