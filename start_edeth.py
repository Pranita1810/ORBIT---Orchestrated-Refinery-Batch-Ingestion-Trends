"""Simple launcher: creates/uses .venv, installs requirements.txt, and runs EDETH."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT_DIR = Path(__file__).resolve().parent
VENV_DIR = ROOT_DIR / ".venv"
REQ_FILE = ROOT_DIR / "requirements.txt"
APP_FILE = ROOT_DIR / "frontend" / "main.py"


def get_venv_python(venv_dir: Path = VENV_DIR) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def activated_env(venv_dir: Path = VENV_DIR) -> dict[str, str]:
    env = os.environ.copy()
    bin_dir = str(venv_dir / ("Scripts" if os.name == "nt" else "bin"))
    env["VIRTUAL_ENV"] = str(venv_dir)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    return env


def ensure_env_files() -> None:
    """Create local .env files from *.env.example templates when missing."""
    pairs = (
        (ROOT_DIR / ".env.example", ROOT_DIR / ".env"),
        (ROOT_DIR / "core" / ".env.example", ROOT_DIR / "core" / ".env"),
    )
    for src, dst in pairs:
        if src.is_file() and not dst.exists():
            shutil.copyfile(src, dst)
            print(f"Created {dst.relative_to(ROOT_DIR)} from {src.relative_to(ROOT_DIR)}. Edit it to set your passwords/keys.")


def main() -> int:
    ensure_env_files()
    venv_python = get_venv_python(VENV_DIR)
    if not venv_python.exists():
        print("Creating virtual environment (.venv)...")
        subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], cwd=ROOT_DIR, check=True)

    env = activated_env(VENV_DIR)

    print("Installing dependencies from requirements.txt...")
    subprocess.run(
        [str(venv_python), "-m", "pip", "install", "-r", str(REQ_FILE)],
        cwd=ROOT_DIR,
        env=env,
        check=True,
    )

    print("Starting ORBIT...")
    return subprocess.call([str(venv_python), str(APP_FILE)], cwd=ROOT_DIR, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
