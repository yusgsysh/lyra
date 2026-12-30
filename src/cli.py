"""Command line interface for lyra (Typer + Rich)."""

from __future__ import annotations

import getpass
import re
import sys
import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from lyra import __version__
from lyra.config import load_project_config
from lyra.core.exceptions import (
    LyraError,
    ConfigError,
    SecretsFileError,
    SecretsError,
)
from lyra.core.project import (
    PROJECT_FILE,
    load_project,
    normalize_tag_filter,
    required_tags,
    select_tasks,
    validate_project,
)
from lyra.core.secrets import (
    DEFAULT_SECRETS_FILE,
    SecretsStore,
    resolve_passphrase,
)
from lyra.engine.executor import build_run_setup
from lyra.engine.scheduler import Scheduler
from lyra.importers.base import (
    add_yaml_file,
    write_imported_project,
)
from lyra.importers.bruno import BrunoImporter
from lyra.importers.opencollection import OpenCollectionImporter
from lyra.importers.postman import PostmanImporter
from lyra.reporting.html import HtmlReporter
from lyra.reporting.json import JsonReporter
from lyra.reporting.junit import JUnitReporter
from lyra.reporting.terminal import TerminalReporter
from lyra.scripting.loader import ScriptLoader
from lyra.utils.logging import configure_logging
from lyra.utils.paths import resolve_project_path
from lyra.utils.redaction import Redactor

app = typer.Typer(
    name="lyra",
    help="Python-first API automation testing framework: YAML projects, Python hooks, DAG execution.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
import_app = typer.Typer(
    help="Import Bruno, OpenCollection or Postman collections into native YAML projects.",
    no_args_is_help=True,
)
secrets_app = typer.Typer(
    help="Manage the encrypted secrets.enc store.",
    no_args_is_help=True,
)
app.add_typer(import_app, name="import")
app.add_typer(secrets_app, name="secrets")

_SECRET_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"lyra {__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the lyra version and exit.",
    ),
) -> None:
    """lyra command line interface."""


def _echo_error(message: str) -> None:
    typer.echo(f"Error: {message}", err=True)


def _parse_assignments(values: list[str], option: str, *, require_value: bool = False) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in values:
        if "=" not in raw:
            raise typer.BadParameter(
                f"Expected NAME=VALUE for {option}, got {raw!r}", param_hint=option
            )
        name, value = raw.split("=", 1)
        name = name.strip()
        if not name:
            raise typer.BadParameter(
                f"Name must not be empty for {option} ({raw!r})", param_hint=option
            )
        if require_value and value == "":
            raise typer.BadParameter(
                f"Value must not be empty for {option} ({name!r})", param_hint=option
            )
        result[name] = value
    return result


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------


@app.command()
def init(
    directory: Path = typer.Argument(Path("."), help="Directory to initialize (default: current directory)."),
    name: Optional[str] = typer.Option(None, "--name", help="Project name (default: directory name)."),
) -> None:
    """Create a starter project in an empty directory (never overwrites project.yaml)."""

    target = directory.resolve()
    if target.exists() and not target.is_dir():
        _echo_error(f"Target exists and is not a directory: {target}")
        raise typer.Exit(code=1)
    project_file = target / PROJECT_FILE
    if project_file.exists():
        _echo_error(f"{project_file} already exists; refusing to overwrite an existing project.")
        raise typer.Exit(code=1)
    project_name = name.strip() if name else (target.name or "lyra-project")
    if not project_name:
        _echo_error("Project name must not be empty.")
        raise typer.Exit(code=1)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _echo_error(f"Cannot create directory {target}: {exc}")
        raise typer.Exit(code=1) from exc

    files: dict[str, str] = {}
    add_yaml_file(
        files,
        "project.yaml",
        {
            "version": "1",
            "name": project_name,
            "description": "Starter lyra project",
            "settings": {"timeout": 30, "retry": {"attempts": 1, "delay": 0.5}, "workers": 4},
            "environments": {"default": "development"},
            "collections": [{"name": "Example", "file": "collections/example.yaml"}],
        },
    )
    add_yaml_file(
        files,
        "environments/development.yaml",
        {
            "version": "1",
            "name": "development",
            "variables": {"base_url": "https://httpbin.org"},
        },
    )
    add_yaml_file(
        files,
        "collections/example.yaml",
        {
            "version": "1",
            "name": "Example",
            "requests": [{"id": "health", "file": "requests/health.yaml", "tags": ["smoke"]}],
        },
    )
    add_yaml_file(
        files,
        "requests/health.yaml",
        {
            "version": "1",
            "id": "health",
            "name": "Health check",
            "tags": ["smoke", "example"],
            "request": {
                "method": "GET",
                "url": "{{base_url}}/get",
                "params": {"source": "lyra"},
                "timeout": 15,
            },
            "assertions": [
                {"status": 200},
                {"json": {"path": "args.source", "equals": "lyra"}},
            ],
        },
    )
    created: list[str] = []
    for relative_path, content in files.items():
        path = resolve_project_path(target, relative_path)
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        created.append(relative_path)
    typer.echo(f"Initialized lyra project {project_name!r} in {target}")
    for relative_path in created:
        typer.echo(f"  created {relative_path}")
    typer.echo("")
    typer.echo("Next steps:")
    typer.echo(f"  lyra validate {directory}")
    typer.echo(f"  lyra list {directory}")
    typer.echo(f"  lyra run {directory}")


# ---------------------------------------------------------------------------
# validate / list
# ---------------------------------------------------------------------------


@app.command()
def validate(
    path: Path = typer.Argument(..., help="Project directory, project.yaml or request YAML file."),
    env: Optional[str] = typer.Option(None, "-e", "--env", help="Environment to validate/load."),
) -> None:
    """Validate project, collection, request, environment and dependency configuration."""

    try:
        summary = validate_project(path, env_name=env)
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Configuration valid: {summary.name}")
    typer.echo(f"  Root: {summary.root}")
    typer.echo(f"  Collections: {summary.collections}")
    typer.echo(f"  Requests: {summary.requests}")
    if summary.environments:
        typer.echo(f"  Environments: {', '.join(summary.environments)}")
    if summary.environment:
        typer.echo(f"  Selected environment: {summary.environment}")
    raise typer.Exit(code=0)


@app.command("list")
def list_command(
    path: Path = typer.Argument(..., help="Project directory, project.yaml or request YAML file."),
    env: Optional[str] = typer.Option(None, "-e", "--env", help="Environment to load."),
    mode: Optional[str] = typer.Option(
        None, "--mode", help="Built-in tag mode: smoke, regression, integration, full."
    ),
    tags: list[str] = typer.Option(
        [],
        "--tags",
        "--include-tags",
        help="Tags to include (comma-separated or repeatable; all required).",
    ),
    exclude_tags: list[str] = typer.Option(
        [],
        "--exclude-tags",
        help="Tags to exclude (comma-separated or repeatable; any match excludes the request).",
    ),
) -> None:
    """List requests in a project or request file."""

    try:
        required_tags(mode, tags)
    except ConfigError as exc:
        raise typer.BadParameter(exc.message, param_hint="'--mode'") from exc
    try:
        loaded = load_project(path, env_name=env)
        tasks = select_tasks(loaded.tasks, mode=mode, tags=tags, exclude_tags=exclude_tags)
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    if not tasks:
        typer.echo(f"No requests in {loaded.name}.")
        raise typer.Exit(code=0)
    table = Table(title=f"{loaded.name} ({len(tasks)} requests)", header_style="bold")
    table.add_column("ID", style="bold", no_wrap=True)
    table.add_column("Name")
    table.add_column("Method", no_wrap=True)
    table.add_column("URL")
    table.add_column("Tags")
    table.add_column("Depends on")
    table.add_column("File", style="dim")
    for task in tasks:
        spec = task.request.request
        depends = ", ".join(dep.id for dep in task.depends_on) or "-"
        table.add_row(
            task.task_id,
            task.request.name,
            spec.method,
            spec.url,
            ", ".join(task.tags) or "-",
            depends,
            task.file or "-",
        )
    Console(markup=False, highlight=False).print(table)
    raise typer.Exit(code=0)


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def _write_report(report: str, output: Optional[Path], result, redactor: Redactor) -> None:
    if report == "json":
        reporter = JsonReporter()
        target = output or Path("lyra-report.json")
    elif report == "junit":
        reporter = JUnitReporter()
        target = output or Path("lyra-junit.xml")
    elif report == "html":
        reporter = HtmlReporter()
        target = output or Path("lyra-report.html")
    else:
        raise AssertionError(f"Unexpected file report format {report!r}")
    try:
        from lyra.reporting.base import write_report_file

        written = write_report_file(target, reporter.render(result, redactor))
    except OSError as exc:
        raise ConfigError(f"Cannot write report to {target}: {exc}") from exc
    typer.echo(f"Report written: {written}")


@app.command()
def run(
    path: Path = typer.Argument(..., help="Project directory, project.yaml or request YAML file."),
    env: Optional[str] = typer.Option(None, "-e", "--env", help="Environment name to load."),
    mode: Optional[str] = typer.Option(
        None, "--mode", help="Built-in tag mode: smoke, regression, integration, full."
    ),
    tags: list[str] = typer.Option(
        [],
        "--tags",
        "--include-tags",
        help="Tags to include (comma-separated or repeatable; all required).",
    ),
    exclude_tags: list[str] = typer.Option(
        [],
        "--exclude-tags",
        help="Tags to exclude (comma-separated or repeatable; any match excludes the request).",
    ),
    workers: Optional[int] = typer.Option(None, "--workers", help="Maximum concurrent requests."),
    var: list[str] = typer.Option(
        [], "--var", help="Override a variable: NAME=VALUE (repeatable, runtime scope)."
    ),
    secret: list[str] = typer.Option(
        [], "--secret", help="Inject a secret: NAME=VALUE (repeatable, never logged)."
    ),
    report: str = typer.Option(
        "terminal", "--report", help="Report format: terminal, json, junit or html."
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Report output path (for json/junit/html)."
    ),
    timeout: Optional[float] = typer.Option(
        None,
        "--timeout",
        help=(
            "Soft run-wide deadline in seconds; pending tasks are cancelled and HTTP "
            "waits are capped, but synchronous Python hooks are not interrupted."
        ),
    ),
    fail_fast: bool = typer.Option(
        False, "--fail-fast", help="Cancel pending tasks after the first failure."
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable debug logging."),
) -> None:
    """Execute requests (with DAG dependencies) from a project or single request file."""

    if report not in ("terminal", "json", "junit", "html"):
        raise typer.BadParameter(
            "must be one of: terminal, json, junit, html", param_hint="'--report'"
        )
    if report == "terminal" and output is not None:
        raise typer.BadParameter(
            "--output is only valid with --report json, --report junit or --report html",
            param_hint="'--output'",
        )
    if workers is not None and workers < 1:
        raise typer.BadParameter("must be at least 1", param_hint="'--workers'")
    if timeout is not None and timeout <= 0:
        raise typer.BadParameter("must be greater than 0", param_hint="'--timeout'")
    try:
        required_tags(mode, tags)
    except ConfigError as exc:
        raise typer.BadParameter(exc.message, param_hint="'--mode'") from exc
    cli_vars = _parse_assignments(var, "--var")
    cli_secrets = _parse_assignments(secret, "--secret", require_value=True)

    try:
        loaded = load_project(path, env_name=env)
        tasks = select_tasks(loaded.tasks, mode=mode, tags=tags, exclude_tags=exclude_tags)
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    if not tasks:
        _echo_error(f"No requests to run in {loaded.name}.")
        raise typer.Exit(code=1)

    redactor = Redactor()
    logger = configure_logging(redactor, verbose=verbose)
    effective_workers = workers if workers is not None else loaded.config.settings.workers
    required = required_tags(mode, tags)
    excluded = normalize_tag_filter(exclude_tags)

    with ScriptLoader(loaded.root) as loader:
        try:
            setup = build_run_setup(
                loaded,
                cli_vars=cli_vars,
                cli_secrets=cli_secrets,
                redactor=redactor,
                logger=logger,
                loader=loader,
                verbose=verbose,
            )
        except LyraError as exc:
            _echo_error(redactor.redact_text(exc.message))
            raise typer.Exit(code=1) from exc
        scheduler = Scheduler(setup, max_workers=effective_workers, fail_fast=fail_fast)
        deadline = time.monotonic() + timeout if timeout is not None else None
        result = scheduler.run(
            tasks,
            mode=mode,
            tags_filter=required,
            exclude_tags_filter=excluded,
            deadline=deadline,
        )

    console = Console(markup=False, highlight=False)
    TerminalReporter(console).report(result, redactor)
    exit_code = 0 if result.success else 1
    if report in ("json", "junit", "html"):
        try:
            _write_report(report, output, result, redactor)
        except LyraError as exc:
            _echo_error(redactor.redact_text(exc.message))
            raise typer.Exit(code=1) from exc
    raise typer.Exit(code=exit_code)


# ---------------------------------------------------------------------------
# import
# ---------------------------------------------------------------------------


def _print_import_summary(output: Path, result) -> None:
    migration = result.migration
    counts = migration.counts()
    typer.echo(f"Imported project: {output}")
    typer.echo(
        "Migration summary: "
        f"{counts['converted']} converted, {counts['partial']} partial, "
        f"{counts['unsupported']} unsupported, {counts['manual']} manual"
    )
    typer.echo(f"Migration report: {output / 'migration' / 'MIGRATION.md'}")
    if counts["partial"] or counts["unsupported"] or counts["manual"]:
        typer.echo("Manual follow-up is required; review the migration report before running.")


@import_app.command("bruno")
def import_bruno(
    source: Path = typer.Argument(
        ...,
        help="Bruno collection directory (bruno.json or opencollection.yml/.yaml).",
    ),
    output: Path = typer.Option(..., "--output", "-o", help="Output directory for the YAML project."),
    name: Optional[str] = typer.Option(None, "--name", help="Override the project name."),
) -> None:
    """Import a Bruno collection. JavaScript is extracted, never executed or translated."""

    try:
        result = BrunoImporter().import_project(source, project_name=name)
        written = write_imported_project(output, result)
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    _print_import_summary(written, result)
    raise typer.Exit(code=0)


@import_app.command("opencollection")
def import_opencollection(
    source: Path = typer.Argument(
        ...,
        help="OpenCollection directory (contains opencollection.yml or .yaml).",
    ),
    output: Path = typer.Option(..., "--output", "-o", help="Output directory for the YAML project."),
    name: Optional[str] = typer.Option(None, "--name", help="Override the project name."),
) -> None:
    """Import a Bruno OpenCollection (YAML) collection."""

    try:
        result = OpenCollectionImporter().import_project(source, project_name=name)
        written = write_imported_project(output, result)
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    _print_import_summary(written, result)
    raise typer.Exit(code=0)


@import_app.command("postman")
def import_postman(
    collection: Path = typer.Argument(..., help="Postman Collection v2.1 JSON file."),
    output: Path = typer.Option(..., "--output", "-o", help="Output directory for the YAML project."),
    environment: list[Path] = typer.Option(
        [],
        "--environment",
        "-e",
        help="Postman environment JSON file (repeatable).",
    ),
    name: Optional[str] = typer.Option(None, "--name", help="Override the project name."),
) -> None:
    """Import a Postman Collection v2.1 and optional Postman environment files."""

    try:
        result = PostmanImporter().import_project(
            collection,
            project_name=name,
            environment_paths=environment,
        )
        written = write_imported_project(output, result)
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    _print_import_summary(written, result)
    raise typer.Exit(code=0)


# ---------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------


def _secrets_file_for(project: Path) -> Path:
    target = project.resolve()
    if not target.exists():
        raise ConfigError(f"Project path does not exist: {project}")
    root = target.parent if target.is_file() else target
    if target.is_file() and target.name != PROJECT_FILE:
        root = target.parent
    project_file = target if target.name == PROJECT_FILE else root / PROJECT_FILE
    if project_file.is_file():
        config = load_project_config(project_file)
        return resolve_project_path(project_file.parent, config.settings.secrets_file)
    return root / DEFAULT_SECRETS_FILE


def _prompt_new_value(name: str) -> str:
    if not sys.stdin.isatty():
        raise SecretsError(
            "No value provided and stdin is not interactive. Pass VALUE as an argument."
        )
    value = getpass.getpass(f"Value for secret {name!r}: ")
    if not value:
        raise SecretsError("Secret value must not be empty")
    return value


def _existing_store(path: Path) -> SecretsStore:
    if not path.is_file():
        raise SecretsFileError(
            f"Secrets file not found: {path}. Run 'lyra secrets init' first."
        )
    passphrase = resolve_passphrase(None, prompt=True, confirm=False)
    return SecretsStore.load(path, passphrase)


@secrets_app.command("init")
def secrets_init(
    project: Path = typer.Option(Path("."), "--project", "-p", help="Project directory or project.yaml."),
) -> None:
    """Initialize an encrypted secrets.enc store in a project."""

    try:
        path = _secrets_file_for(project)
        if path.exists():
            raise SecretsFileError(
                f"Secrets file already exists: {path}. Use 'lyra secrets set' to modify it."
            )
        passphrase = resolve_passphrase(None, prompt=True, confirm=True)
        SecretsStore.create(path, passphrase)
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Initialized secrets store: {path}")
    raise typer.Exit(code=0)


@secrets_app.command("set")
def secrets_set(
    name: str = typer.Argument(..., help="Secret name."),
    value: Optional[str] = typer.Argument(None, help="Secret value (omit to be prompted securely)."),
    project: Path = typer.Option(Path("."), "--project", "-p", help="Project directory or project.yaml."),
) -> None:
    """Add or update a secret (value is never echoed)."""

    try:
        if not _SECRET_NAME_RE.match(name):
            raise SecretsError(
                f"Invalid secret name {name!r}; use letters, digits, '_', '-' or '.' (starting with a letter/underscore)"
            )
        path = _secrets_file_for(project)
        secret_value = value if value is not None else _prompt_new_value(name)
        if secret_value == "":
            raise SecretsError("Secret value must not be empty")
        store = _existing_store(path)
        store.set(name, secret_value)
        store.save()
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Secret {name!r} stored in {path}")
    raise typer.Exit(code=0)


@secrets_app.command("list")
def secrets_list(
    project: Path = typer.Option(Path("."), "--project", "-p", help="Project directory or project.yaml."),
) -> None:
    """List secret names (values are never shown)."""

    try:
        path = _secrets_file_for(project)
        store = _existing_store(path)
        names = store.names()
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    if not names:
        typer.echo("No secrets stored.")
    else:
        for name in names:
            typer.echo(name)
    raise typer.Exit(code=0)


@secrets_app.command("delete")
def secrets_delete(
    name: str = typer.Argument(..., help="Secret name to delete."),
    project: Path = typer.Option(Path("."), "--project", "-p", help="Project directory or project.yaml."),
) -> None:
    """Delete a secret from the encrypted store."""

    try:
        path = _secrets_file_for(project)
        store = _existing_store(path)
        if not store.delete(name):
            raise SecretsError(f"Secret {name!r} was not found in {path}")
        store.save()
    except LyraError as exc:
        _echo_error(exc.message)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Secret {name!r} deleted from {path}")
    raise typer.Exit(code=0)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
