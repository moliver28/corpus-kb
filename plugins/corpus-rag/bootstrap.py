"""First-run prerequisites: assume the machine has nothing.

The plugin needs ``uv`` (which fetches Python 3.12 itself) and Ollama with
the embedding model. This module finds each one and installs it in the
user's folder when it is missing. Stdlib only. ``corpus-rag bootstrap``
and the setup engine step both call ``ensure_prereqs``.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

UV_SH_URL = "https://astral.sh/uv/install.sh"
UV_PS1_URL = "https://astral.sh/uv/install.ps1"
OLLAMA_SH_URL = "https://ollama.com/install.sh"
OLLAMA_WIN_EXE = "https://ollama.com/download/OllamaSetup.exe"
OLLAMA_BASE = "http://127.0.0.1:11434"
# A range, so a Python 3.12 or 3.13 already on the machine is reused and nothing downloads.
PYTHON_VERSION = ">=3.12,<3.14"
EMBEDDING_MODEL = "qwen3-embedding:4b"
INSTALL_TIMEOUT = 1800


class BootstrapError(Exception):
    """A prerequisite could not be installed. The message names the fix."""


def _is_windows() -> bool:
    return platform.system() == "Windows"


def _run(cmd: list[str], timeout: int = INSTALL_TIMEOUT, env: dict | None = None):
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False, env=env
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BootstrapError(f"{cmd[0]} failed: {exc}") from exc


def _download(url: str, dest: Path) -> Path:
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "corpus-rag-bootstrap/1.0"})
        with urllib.request.urlopen(request, timeout=120) as resp, dest.open("wb") as out:
            shutil.copyfileobj(resp, out)
    except OSError as exc:
        raise BootstrapError(f"Could not download {url}: {exc}. Check the network.") from exc
    return dest


# ---------------------------------------------------------------------------
# uv (and through it Python 3.12)
# ---------------------------------------------------------------------------


def find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    home = Path.home()
    for rel in (".local/bin/uv", ".cargo/bin/uv", ".local/bin/uv.exe"):
        cand = home / rel
        if cand.is_file():
            return str(cand)
    return None


def ensure_uv() -> str:
    """The path to ``uv``. Installs it in the user's folder when missing."""
    existing = find_uv()
    if existing:
        return existing
    env = {**os.environ, "UV_NO_MODIFY_PATH": "1"}
    with tempfile.TemporaryDirectory() as tmp:
        if _is_windows():
            script = _download(UV_PS1_URL, Path(tmp) / "uv-install.ps1")
            cmd = ["powershell", "-ExecutionPolicy", "ByPass", "-File", str(script)]
        else:
            script = _download(UV_SH_URL, Path(tmp) / "uv-install.sh")
            cmd = ["sh", str(script)]
        result = _run(cmd, env=env)
    found = find_uv()
    if result.returncode != 0 or not found:
        tail = (result.stderr or result.stdout or "").strip()[-300:]
        raise BootstrapError(
            f"Could not install uv: {tail}. Install it from https://docs.astral.sh/uv/ and run again."
        )
    return found


# ---------------------------------------------------------------------------
# Ollama and the embedding model
# ---------------------------------------------------------------------------


def find_ollama() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    home = Path.home()
    if OLLAMA_HOME.is_dir():
        # The archive layout is not pinned: take the first executable named ollama.
        for cand in sorted(OLLAMA_HOME.rglob("ollama")):
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    for cand in (
        Path("/Applications/Ollama.app/Contents/Resources/ollama"),
        home / "Applications" / "Ollama.app" / "Contents" / "Resources" / "ollama",
        home / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe",
        Path("/opt/homebrew/bin/ollama"),
        Path("/usr/local/bin/ollama"),
    ):
        if cand.is_file():
            return str(cand)
    return None


def ollama_up() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_BASE}/api/tags", timeout=3):
            return True
    except OSError:
        return False


def ollama_models() -> list[str]:
    try:
        with urllib.request.urlopen(f"{OLLAMA_BASE}/api/tags", timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError):
        return []
    return [m["name"] for m in data.get("models", []) if isinstance(m, dict) and "name" in m]


OLLAMA_HOME = Path.home() / ".local" / "share" / "ollama"
OLLAMA_URLS = {
    "Darwin": "https://ollama.com/download/ollama-darwin.tgz",
    "Linux-x86_64": "https://ollama.com/download/ollama-linux-amd64.tar.zst",
    "Linux-aarch64": "https://ollama.com/download/ollama-linux-arm64.tar.zst",
    "Linux-arm64": "https://ollama.com/download/ollama-linux-arm64.tar.zst",
}


def _extract_archive(archive: Path, dest: Path) -> None:
    """Unpack a .tgz or .tar.zst with the system tar. No sudo. Keeps the exec bit."""
    dest.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".tar.zst"):
        if shutil.which("zstd"):
            cmd = ["tar", "--use-compress-program=zstd", "-xf", str(archive), "-C", str(dest)]
        else:
            # No zstd tool on a bare machine: let uv run a one-off zstandard reader.
            code = (
                "import sys,tarfile,zstandard;"
                "r=zstandard.ZstdDecompressor().stream_reader(open(sys.argv[1],'rb'));"
                "tarfile.open(fileobj=r,mode='r|').extractall(sys.argv[2])"
            )
            cmd = [ensure_uv(), "run", "--no-project", "--with", "zstandard", "python", "-c", code,
                   str(archive), str(dest)]
    else:
        cmd = ["tar", "-xzf", str(archive), "-C", str(dest)]
    result = _run(cmd)
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip()[-300:]
        raise BootstrapError(f"Could not unpack Ollama: {tail}")


def install_ollama() -> str:
    """Install Ollama in the user's folder. No sudo, no package manager needed."""
    system = platform.system()
    if system == "Darwin" and shutil.which("brew"):
        result = _run(["brew", "install", "ollama"])
        if result.returncode == 0 and find_ollama():
            return find_ollama() or ""
    key = system if system == "Darwin" else f"{system}-{platform.machine()}"
    with tempfile.TemporaryDirectory() as tmp:
        if system in ("Darwin", "Linux") and key in OLLAMA_URLS:
            url = OLLAMA_URLS[key]
            print(f"corpus-rag: downloading Ollama from {url} (large, one time) ...", flush=True)
            archive = _download(url, Path(tmp) / Path(url).name)
            _extract_archive(archive, OLLAMA_HOME)
        elif system == "Windows":
            print("corpus-rag: downloading the Ollama installer (large, one time) ...", flush=True)
            exe = _download(OLLAMA_WIN_EXE, Path(tmp) / "OllamaSetup.exe")
            _run([str(exe), "/SILENT"])
        else:
            raise BootstrapError(
                f"No Ollama build for {system} {platform.machine()}. Install it from https://ollama.com."
            )
    found = find_ollama()
    if not found:
        raise BootstrapError(
            "Could not install Ollama. Install it from https://ollama.com/download and run again."
        )
    return found


def start_ollama(binary: str) -> None:
    if ollama_up():
        return
    kwargs: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if _is_windows():
        kwargs["creationflags"] = 0x00000008  # DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([binary, "serve"], **kwargs)  # noqa: S603
    except OSError as exc:
        raise BootstrapError(f"Could not start Ollama: {exc}") from exc
    for _ in range(60):
        if ollama_up():
            return
        time.sleep(1)
    raise BootstrapError("Ollama did not answer on port 11434 after 60 seconds.")


def ensure_ollama(model: str = EMBEDDING_MODEL) -> str:
    binary = find_ollama() or install_ollama()
    start_ollama(binary)
    if not any(name == model or name.startswith(model + ":") for name in ollama_models()):
        result = _run([binary, "pull", model])
        if result.returncode != 0:
            tail = (result.stderr or result.stdout or "").strip()[-300:]
            raise BootstrapError(f"Could not pull {model}: {tail}")
    return binary


def ensure_prereqs(with_ollama: bool = True) -> list[str]:
    """Install what is missing. Returns one status line per prerequisite."""
    lines = [f"ok: uv at {ensure_uv()} (reuses Python {PYTHON_VERSION} when present, fetches it when not)."]
    if with_ollama:
        lines.append(f"ok: Ollama at {ensure_ollama()} with {EMBEDDING_MODEL}.")
    return lines
