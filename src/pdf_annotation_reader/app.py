from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from .config import Config
from .ui import MainWindow


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    root = project_root()
    config = Config.load(root / "config/defaults.toml", root / "config/user.toml")
    app = QApplication(argv)
    window = MainWindow(config)
    window.show()
    if len(argv) > 1:
        window.load_file(Path(argv[1]))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
