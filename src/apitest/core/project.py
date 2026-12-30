"""Project discovery, loading, validation and tag-based task selection."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from apitest.config import (
    CollectionConfig,
    EnvironmentConfig,
    ProjectConfig,
    RequestConfig,
    load_collection_config,
    load_environment_config,
    load_project_config,
    load_request_config,
)
from apitest.core.collection import DependencySpec, TaskSpec
from apitest.core.exceptions import (
    ConfigError,
    NoTasksSelectedError,
    ProjectNotFoundError,
)
from apitest.engine.dependency import validate_dependencies
from apitest.utils.paths import find_project_root, resolve_project_path
from apitest.utils.redaction import is_sensitive_key
from apitest.variables.environment import EnvValue, build_environment_values, load_dotenv_file
from apitest.variables.interpolation import extract_variable_names
from apitest.variables.manager import Scope, VariableEntry

PROJECT_FILE = "project.yaml"

#: Built-in modes are only tag filters; the execution engine has no mode logic.
MODE_TAGS: dict[str, tuple[str, ...]] = {
    "smoke": ("smoke",),
    "regression": ("regression",),
    "integration": ("integration",),
    "full": (),
}

_ENV_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass
class LoadedProject:
    root: Path
    config: ProjectConfig
    environment_name: str | None
    environment: EnvironmentConfig | None
    environment_entries: dict[str, VariableEntry]
    dotenv: dict[str, str]
    secrets_file: Path
    tasks: list[TaskSpec]
    standalone: bool = False

    @property
    def name(self) -> str:
        return self.config.name

    def task_by_id(self, task_id: str) -> TaskSpec | None:
        for task in self.tasks:
            if task.task_id == task_id:
                return task
        return None


@dataclass(frozen=True)
class ValidationSummary:
    name: str
    root: Path
    collections: int
    requests: int
    environments: list[str]
    environment: str | None
    standalone: bool = False


# ---------------------------------------------------------------------------
# Environment helpers
# ---------------------------------------------------------------------------


def _validate_env_name(name: str) -> None:
    if not _ENV_NAME_RE.match(name) or name in (".", ".."):
        raise ConfigError(f"Invalid environment name {name!r} (use letters, digits, '.', '_' or '-')")


def _environment_path(root: Path, config: ProjectConfig, name: str) -> Path:
    _validate_env_name(name)
    files = config.environments.files
    if name in files:
        return resolve_project_path(root, files[name])
    directory = resolve_project_path(root, config.environments.directory)
    for suffix in (".yaml", ".yml"):
        candidate = directory / f"{name}{suffix}"
        if candidate.is_file():
            return candidate
    return directory / f"{name}.yaml"


def available_environment_names(root: Path, config: ProjectConfig) -> list[str]:
    names: set[str] = set(config.environments.files)
    directory = resolve_project_path(root, config.environments.directory)
    if directory.is_dir():
        for path in directory.iterdir():
            if path.is_file() and path.suffix in (".yaml", ".yml"):
                names.add(path.stem)
    return sorted(names)


def _load_environment_config(root: Path, config: ProjectConfig, name: str) -> tuple[EnvironmentConfig, Path]:
    path = _environment_path(root, config, name)
    if not path.is_file():
        available = available_environment_names(root, config)
        hint = f"; available: {', '.join(available)}" if available else ""
        raise ConfigError(f"Environment {name!r} was not found at {path}{hint}")
    try:
        relative = str(path.relative_to(root))
    except ValueError:
        relative = str(path)
    return load_environment_config(path, expected_name=name), Path(relative)


def _environment_entries(
    root: Path,
    config: ProjectConfig,
    environment_name: str | None,
    environment: EnvironmentConfig | None,
) -> tuple[dict[str, VariableEntry], dict[str, str]]:
    base_dotenv: dict[str, str] = {}
    base_env_file = config.settings.env_file
    if base_env_file:
        base_dotenv = load_dotenv_file(resolve_project_path(root, base_env_file))
    extra_dotenv: dict[str, str] = {}
    if environment is not None and environment.env_file:
        extra_path = resolve_project_path(root, environment.env_file, must_exist=True)
        extra_dotenv = load_dotenv_file(extra_path)
    values: list[EnvValue] = build_environment_values(
        environment,
        dotenv=base_dotenv,
        extra_dotenv=extra_dotenv,
        process_env=os.environ,
    )
    entries: dict[str, VariableEntry] = {}
    for item in values:
        entries[item.name] = VariableEntry(
            name=item.name,
            value=item.value,
            scope=Scope.ENVIRONMENT,
            origin=item.origin,
            sensitive=is_sensitive_key(item.name),
        )
    dotenv_effective = {**base_dotenv, **extra_dotenv}
    return entries, dotenv_effective


# ---------------------------------------------------------------------------
# Collection/task loading
# ---------------------------------------------------------------------------


def _relative_display(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _referenced_variables(task: TaskSpec) -> list[str]:
    """Return template variable names referenced by the rendered request spec.

    Only values are scanned: mapping keys (header/param/JSON field names) are
    never rendered by ``render_request``.
    """

    names: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, str):
            for name in extract_variable_names(value):
                if name not in names:
                    names.append(name)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    walk(task.request.request.model_dump(by_alias=True))
    return names


def _infer_dependencies(tasks: list[TaskSpec], *, defined_variables: set[str]) -> None:
    """Add ``depends_on`` edges for variables extracted by a unique other task.

    Variables already defined in the request, collection, environment or global
    scopes are ignored. Ambiguous producers and producers already listed
    explicitly in ``depends_on`` are left alone.
    """

    producers: dict[str, list[str]] = {}
    for task in tasks:
        for name in task.request.extract:
            producers.setdefault(name, []).append(task.task_id)
    task_order = {task.task_id: index for index, task in enumerate(tasks)}
    for task in tasks:
        defined = (
            defined_variables
            | set(task.collection_variables)
            | set(task.request.variables)
        )
        explicit_ids = {dep.id for dep in task.depends_on}
        inferred: dict[str, list[str]] = {}
        for name in _referenced_variables(task):
            if name in defined:
                continue
            owners = producers.get(name, [])
            if len(owners) != 1:
                continue
            owner = owners[0]
            if owner == task.task_id or owner in explicit_ids:
                continue
            inferred.setdefault(owner, []).append(name)
        for owner in sorted(inferred, key=task_order.__getitem__):
            task.depends_on.append(
                DependencySpec(id=owner, outputs={name: name for name in inferred[owner]})
            )


def _load_tasks(
    root: Path,
    config: ProjectConfig,
    *,
    defined_variables: set[str] | None = None,
) -> list[TaskSpec]:
    tasks: list[TaskSpec] = []
    seen_ids: dict[str, str] = {}
    for reference in config.collections:
        collection_path = resolve_project_path(root, reference.file, must_exist=True)
        collection: CollectionConfig = load_collection_config(collection_path)
        for entry in collection.requests:
            if not entry.enabled:
                continue
            request_path = resolve_project_path(root, entry.file, must_exist=True)
            request: RequestConfig = load_request_config(request_path)
            if entry.id in seen_ids:
                raise ConfigError(
                    f"Duplicate request id {entry.id!r} (collection {collection.name!r} and {seen_ids[entry.id]!r})"
                )
            seen_ids[entry.id] = collection.name
            dependencies: list[DependencySpec] = []
            for dep in entry.depends_on:
                if isinstance(dep, str):
                    dependencies.append(DependencySpec(id=dep, outputs=None))
                else:
                    dependencies.append(DependencySpec(id=dep.id, outputs=dict(dep.outputs)))
            tags: list[str] = []
            for tag in (*request.tags, *collection.tags, *entry.tags):
                cleaned = tag.strip().lower()
                if cleaned and cleaned not in tags:
                    tags.append(cleaned)
            tasks.append(
                TaskSpec(
                    task_id=entry.id,
                    request=request,
                    collection_name=collection.name,
                    collection_variables=dict(collection.variables),
                    tags=tags,
                    depends_on=dependencies,
                    file=_relative_display(root, request_path),
                )
            )
    if config.infer_dependencies:
        _infer_dependencies(
            tasks,
            defined_variables=(defined_variables or set()) | set(config.variables),
        )
    validate_dependencies(
        [task.task_id for task in tasks],
        {task.task_id: task.depends_on for task in tasks},
    )
    return tasks


def _load_directory_project(root: Path, env_name: str | None) -> LoadedProject:
    root = root.resolve()
    project_file = root / PROJECT_FILE
    if not project_file.is_file():
        raise ProjectNotFoundError(f"No {PROJECT_FILE} found in {root}")
    config = load_project_config(project_file)
    selected_env = env_name if env_name is not None else config.environments.default
    environment: EnvironmentConfig | None = None
    if selected_env is not None:
        environment, _relative = _load_environment_config(root, config, selected_env)
    env_entries, dotenv = _environment_entries(root, config, selected_env, environment)
    secrets_file = resolve_project_path(root, config.settings.secrets_file)
    tasks = _load_tasks(root, config, defined_variables=set(env_entries))
    return LoadedProject(
        root=root,
        config=config,
        environment_name=selected_env,
        environment=environment,
        environment_entries=env_entries,
        dotenv=dotenv,
        secrets_file=secrets_file,
        tasks=tasks,
        standalone=False,
    )


def _synthetic_project(root: Path) -> ProjectConfig:
    return ProjectConfig.model_validate({"version": "1", "name": root.name or "standalone"})


def _load_standalone(request_file: Path, env_name: str | None) -> LoadedProject:
    file = request_file.resolve()
    if not file.is_file():
        raise ConfigError(f"Request file not found: {request_file}")
    request = load_request_config(file)
    project_root = find_project_root(file)
    if project_root is not None:
        loaded = _load_directory_project(project_root, env_name)
        matched = next(
            (task for task in loaded.tasks if (loaded.root / task.file).resolve() == file),
            None,
        )
        if matched is not None:
            # A single-file run executes just that request, without DAG edges.
            loaded.tasks = [replace(matched, depends_on=[])]
        else:
            loaded.tasks = [
                TaskSpec(
                    task_id=request.id,
                    request=request,
                    collection_name="",
                    collection_variables={},
                    tags=list(request.tags),
                    depends_on=[],
                    file=_relative_display(loaded.root, file),
                )
            ]
        loaded.standalone = True
        return loaded
    root = file.parent
    config = _synthetic_project(root)
    env_entries, dotenv = _environment_entries(root, config, None, None)
    task = TaskSpec(
        task_id=request.id,
        request=request,
        collection_name="",
        collection_variables={},
        tags=list(request.tags),
        depends_on=[],
        file=file.name,
    )
    return LoadedProject(
        root=root,
        config=config,
        environment_name=None,
        environment=None,
        environment_entries=env_entries,
        dotenv=dotenv,
        secrets_file=root / config.settings.secrets_file,
        tasks=[task],
        standalone=True,
    )


def load_project(path: str | Path, *, env_name: str | None = None) -> LoadedProject:
    """Load a project directory, ``project.yaml``, or a standalone request YAML."""

    target = Path(path).resolve()
    if not target.exists():
        raise ProjectNotFoundError(f"Path does not exist: {path}")
    if target.is_dir():
        return _load_directory_project(target, env_name)
    if target.name == PROJECT_FILE:
        return _load_directory_project(target.parent, env_name)
    if target.suffix.lower() in (".yaml", ".yml"):
        return _load_standalone(target, env_name)
    raise ConfigError(
        f"Unsupported path {path}: expected a project directory, project.yaml, or a request YAML file"
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _validate_script_paths(root: Path, request: RequestConfig) -> None:
    for hook in ("pre_request", "post_response", "test"):
        raw = getattr(request.scripts, hook)
        if raw is not None:
            resolve_project_path(root, raw)  # rejects escaping paths; missing files are allowed


def validate_project(path: str | Path, *, env_name: str | None = None) -> ValidationSummary:
    """Validate all configuration files and the dependency graph."""

    loaded = load_project(path, env_name=env_name)
    environments: list[str] = []
    if not loaded.standalone:
        names = set(loaded.config.environments.files)
        directory = resolve_project_path(loaded.root, loaded.config.environments.directory)
        if directory.is_dir():
            names.update(
                item.stem for item in directory.iterdir() if item.is_file() and item.suffix in (".yaml", ".yml")
            )
        for name in sorted(names):
            env_config, _rel = _load_environment_config(loaded.root, loaded.config, name)
            if env_config.env_file:
                resolve_project_path(loaded.root, env_config.env_file, must_exist=True)
            environments.append(name)
        # Environment referenced by default must exist even when no env was selected.
        default = loaded.config.environments.default
        if env_name is None and default is not None and default not in environments:
            _load_environment_config(loaded.root, loaded.config, default)
    elif loaded.environment_name is not None:
        environments.append(loaded.environment_name)
    for task in loaded.tasks:
        _validate_script_paths(loaded.root, task.request)
    return ValidationSummary(
        name=loaded.name,
        root=loaded.root,
        collections=len(loaded.config.collections),
        requests=len(loaded.tasks),
        environments=environments,
        environment=loaded.environment_name,
        standalone=loaded.standalone,
    )


# ---------------------------------------------------------------------------
# Tag/mode filtering
# ---------------------------------------------------------------------------


def normalize_tag_filter(tags: str | list[str] | tuple[str, ...] | None) -> list[str]:
    if tags is None:
        return []
    raw_items = tags.split(",") if isinstance(tags, str) else list(tags)
    result: list[str] = []
    for raw in raw_items:
        for piece in str(raw).split(","):
            cleaned = piece.strip().lower()
            if cleaned and cleaned not in result:
                result.append(cleaned)
    return result


def required_tags(mode: str | None, tags: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Combine mode and explicit tags; all returned tags must be present (AND)."""

    result: list[str] = []
    if mode:
        key = mode.strip().lower()
        if key not in MODE_TAGS:
            raise ConfigError(
                f"Unknown mode {mode!r}; built-in modes: {', '.join(MODE_TAGS)}"
            )
        result.extend(MODE_TAGS[key])
    for tag in normalize_tag_filter(tags):
        if tag not in result:
            result.append(tag)
    return result


def select_tasks(
    tasks: list[TaskSpec],
    *,
    mode: str | None = None,
    tags: str | list[str] | tuple[str, ...] | None = None,
    include_dependencies: bool = True,
) -> list[TaskSpec]:
    """Select tasks matching every required tag.

    ``--mode`` only expands to tag names.  A comma-separated ``--tags`` list is
    an AND filter.  Dependencies of selected tasks are included automatically
    so the DAG remains executable.
    """

    required = required_tags(mode, tags)
    if not required:
        return list(tasks)
    selected_ids = {
        task.task_id for task in tasks if all(tag in task.tags for tag in required)
    }
    if not selected_ids:
        raise NoTasksSelectedError(
            "No requests matched the filter: " + ", ".join(required)
        )
    if include_dependencies:
        by_id = {task.task_id: task for task in tasks}
        stack = list(selected_ids)
        while stack:
            current = by_id[stack.pop()]
            for dep in current.depends_on:
                if dep.id not in selected_ids and dep.id in by_id:
                    selected_ids.add(dep.id)
                    stack.append(dep.id)
    return [task for task in tasks if task.task_id in selected_ids]
