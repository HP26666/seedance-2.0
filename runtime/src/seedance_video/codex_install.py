from __future__ import annotations

import json
import os
import shutil
import tomllib
from pathlib import Path
from typing import Any

from .errors import VideoRuntimeError


SERVER_NAME = "seedance_video"


def config_path() -> Path:
    home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    return home / "config.toml"


def install_codex(runtime_dir: Path | None = None) -> dict[str, Any]:
    runtime = (runtime_dir or Path(__file__).resolve().parents[2]).resolve()
    uv = shutil.which("uv")
    if uv is None:
        raise VideoRuntimeError("uv is required to register the local MCP server")
    target = config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    current = target.read_text(encoding="utf-8") if target.exists() else ""
    parsed = tomllib.loads(current) if current.strip() else {}
    servers = parsed.get("mcp_servers", {})
    if SERVER_NAME in servers:
        return {"installed": False, "reason": "already_exists", "config": str(target), "server": servers[SERVER_NAME]}
    stanza = (
        f"\n[mcp_servers.{SERVER_NAME}]\n"
        f"command = {json.dumps(str(Path(uv).resolve()))}\n"
        f"args = [{json.dumps('--directory')}, {json.dumps(str(runtime))}, {json.dumps('run')}, "
        f"{json.dumps('seedance-video-mcp')}]\n"
    )
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        if current and not current.endswith("\n"):
            handle.write("\n")
        handle.write(stanza)
    return {"installed": True, "config": str(target), "server_name": SERVER_NAME, "runtime": str(runtime)}
