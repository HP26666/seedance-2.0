from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from .auth import auth_status, set_credential
from .codex_install import install_codex
from .engine import VideoEngine, default_override_path
from .errors import VideoRuntimeError
from .manifest import manifest_from_project_state
from .models import VideoProject
from .utils import atomic_write_json


app = typer.Typer(help="Auditable five-provider video runtime", no_args_is_help=True)
auth_app = typer.Typer(help="Store provider credentials in the OS credential manager")
pricing_app = typer.Typer(help="Inspect and override versioned prices")
codex_app = typer.Typer(help="Register the local MCP server with Codex")
project_app = typer.Typer(help="Create and inspect project manifests")
app.add_typer(auth_app, name="auth")
app.add_typer(pricing_app, name="pricing")
app.add_typer(codex_app, name="codex")
app.add_typer(project_app, name="project")


def _print(value: Any) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _engine(work_root: Path | None = None) -> VideoEngine:
    return VideoEngine(work_root=work_root)


@app.callback()
def main_callback() -> None:
    """Run paid generation only through a prepared approval ID."""


@app.command("capabilities")
def capabilities(provider: str | None = None, model: str | None = None) -> None:
    _print(_engine().capabilities(provider, model))


@app.command("validate")
def validate(manifest: Path) -> None:
    _print(_engine().validate_project(manifest))


@app.command("prepare")
def prepare(manifest: Path, clip: Annotated[list[str] | None, typer.Option("--clip")] = None) -> None:
    _print(_engine().prepare_batch(manifest, clip).model_dump(mode="json"))


@app.command("submit")
def submit(manifest: Path, approval_id: str) -> None:
    _print(_engine().submit_batch(manifest, approval_id))


@app.command("status")
def status(project_id: str) -> None:
    _print(_engine().project_status(project_id))


@app.command("sync")
def sync(
    project_id: str,
    wait: bool = typer.Option(False, help="Poll until all known tasks are terminal"),
    interval: int = 15,
    timeout: int = 3600,
) -> None:
    engine = _engine()
    _print(engine.sync_until_terminal(project_id, interval, timeout) if wait else engine.sync_project(project_id))


@app.command("retry")
def retry(manifest: Path, clip: Annotated[list[str] | None, typer.Option("--clip")] = None) -> None:
    _print(_engine().retry_batch(manifest, clip).model_dump(mode="json"))


@app.command("cancel")
def cancel(project_id: str, task_id: str) -> None:
    _print(_engine().cancel_task(project_id, task_id))


@app.command("finalize")
def finalize(manifest: Path) -> None:
    _print(_engine().finalize(manifest))


@auth_app.command("set")
def auth_set(
    provider: str,
    field: str | None = typer.Option(None, "--field"),
    value_stdin: bool = typer.Option(False, "--value-stdin"),
) -> None:
    value = sys.stdin.read().strip() if value_stdin else None
    stored_field = set_credential(provider, field, value)
    _print({"provider": provider, "field": stored_field, "stored": True})


@auth_app.command("status")
def show_auth_status() -> None:
    _print(auth_status())


@pricing_app.command("show")
def pricing_show() -> None:
    _print(_engine().catalog.show())


@pricing_app.command("override")
def pricing_override(source: Path) -> None:
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
    target = default_override_path()
    atomic_write_json(target, data)
    _print({"installed": str(target)})


@codex_app.command("install")
def codex_install() -> None:
    _print(install_codex())


@project_app.command("from-state")
def project_from_state(
    project_state: Path,
    output: Path,
    provider: str = "ark",
    model: str = "doubao-seedance-2.0",
    max_cost_rmb: str = "100",
) -> None:
    data = manifest_from_project_state(project_state, provider, model, max_cost_rmb)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    _print({"manifest": str(output.resolve()), "shots": len(data["shots"])})


@project_app.command("schema")
def project_schema() -> None:
    _print(VideoProject.model_json_schema())


def app_entry() -> None:
    try:
        app()
    except VideoRuntimeError as exc:
        typer.echo(json.dumps({"error": str(exc)}, ensure_ascii=False), err=True)
        raise typer.Exit(1) from exc


if __name__ == "__main__":
    app_entry()
