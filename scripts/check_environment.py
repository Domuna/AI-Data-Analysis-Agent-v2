"""Check the project's locked environment without credentials or network access."""

from contextlib import closing
from importlib import import_module, metadata
from pathlib import Path
import platform
import sqlite3
import struct
import sys


def main() -> int:
    project = Path(__file__).resolve().parents[1]
    problems = []
    if sys.prefix == sys.base_prefix:
        problems.append("Start this check using the project's virtual environment.")
    if sys.version_info[:2] != (3, 12) or sys.platform != "win32" or struct.calcsize("P") != 8:
        problems.append("The checked-in wheel lock targets Windows x64 and CPython 3.12.")
    for line in (project / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        package, fixed = line.split(maxsplit=1)[0].split("==", 1)
        try:
            installed = metadata.version(package)
        except metadata.PackageNotFoundError:
            installed = "missing"
        if installed != fixed:
            problems.append(f"{package}: expected {fixed}, found {installed}")
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    for package in ("streamlit", "pandas", "plotly", "jsonschema", "psutil", "openai", "httpx"):
        import_module(package)
        print(f"{package} {metadata.version(package)}")
    with closing(sqlite3.connect(":memory:")) as connection:
        print(f"SQLite {connection.execute('SELECT sqlite_version()').fetchone()[0]}")
    print(f"CPython {platform.python_version()} / {platform.machine()} / isolated virtual environment")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
