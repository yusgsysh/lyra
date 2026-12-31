"""Project discovery, loading, validation and tag-based task selection."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from lyra.config import (
    CollectionConfig,
    EnvironmentConfig,
    ProjectConfig,
    RequestConfig,
    load_collection_config,
    load_environment_config,
    load_project_config,
    load_request_config,
)
from lyra.core.collection import (
    OUTPUT_REFERENCE_PREFIX,
    DependencySpec,
    TaskSpec,
    output_reference,
)
from lyra.core.exceptions import (
    ConfigError,
    NoTasksSelectedError,
    ProjectNotFoundError,
)
from lyra.engine.dependency import validate_dependencies
from lyra.utils.paths import find_project_root, resolve_project_path
from lyra.utils.redaction import is_sensitive_key
from lyra.variables.environment import EnvValue, build_environment_values, load_dotenv_file
from lyra.variables.interpolation import extract_variable_names
from lyra.variables.manager import Scope, VariableEntry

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
    declared_sensitive = {name.strip().lower() for name in config.sensitive_fields if name.strip()}
    if environment is not None:
        declared_sensitive.update(
            name.strip().lower() for name in environment.sensitive_fields if name.strip()
        )
    entries: dict[str, VariableEntry] = {}
    for item in values:
        entries[item.name] = VariableEntry(
            name=item.name,
            value=item.value,
            scope=Scope.ENVIRONMENT,
            origin=item.origin,
            sensitive=is_sensitive_key(item.name) or item.name.lower() in declared_sensitive,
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


_MISSING_STATIC = object()
_UNKNOWN_STATIC = object()


def _walk_template_names(value: object) -> Iterator[str]:
    """Yield template names from string values, skipping mapping keys.

    Mapping keys (header/param/JSON field names) are never rendered by
    ``render_request``.
    """

    if isinstance(value, str):
        yield from extract_variable_names(value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_template_names(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_template_names(item)


def _lookup_static_variable(
    name: str,
    task: TaskSpec,
    *,
    environment_values: Mapping[str, Any],
    secret_names: set[str],
    global_variables: Mapping[str, Any],
) -> object:
    """Return a variable's configured value, or a sentinel.

    Scope order matches runtime resolution: request > collection > environment
    (resolved secrets override plain environment values) > global.
    """

    if name in task.request.variables:
        return task.request.variables[name]
    if name in task.collection_variables:
        return task.collection_variables[name]
    if name in secret_names:
        return _UNKNOWN_STATIC
    if name in environment_values:
        return environment_values[name]
    if name in global_variables:
        return global_variables[name]
    return _MISSING_STATIC


def _request_template_values(task: TaskSpec) -> Iterator[object]:
    """Yield only request values that ``render_request`` actually interpolates."""

    spec = task.request.request
    yield spec.url
    yield spec.params
    yield spec.headers
    yield spec.cookies
    if spec.body is not None:
        body = spec.body.model_dump(by_alias=True)
        if spec.body.raw is None and spec.body.file is None:
            # content_type is interpolated only for raw and file bodies.
            body.pop("content_type", None)
        yield body
    if spec.auth is not None:
        yield spec.auth.model_dump(by_alias=True)
    yield from task.request.variables.values()


def _reject_reserved_variable_names(names: Mapping[str, Any], source: str) -> None:
    for name in names:
        if isinstance(name, str) and name.startswith(OUTPUT_REFERENCE_PREFIX):
            raise ConfigError(
                f"Variable name {name!r} in {source} uses reserved prefix "
                f"{OUTPUT_REFERENCE_PREFIX!r} (reserved for task output references)"
            )


def _collect_task_references(
    task: TaskSpec,
    *,
    environment_values: Mapping[str, Any],
    secret_names: set[str],
    global_variables: Mapping[str, Any],
) -> list[str]:
    """Return qualified ``tasks.*`` references reachable from a task's expressions.

    Static variable definitions (request/collection/environment/global) are
    followed recursively so references hidden inside derived variables still
    create dependency edges, matching Terraform's expression-based graph.
    """

    references: list[str] = []
    seen_references: set[str] = set()
    visited_variables: set[str] = set()

    def visit(value: object) -> None:
        for name in _walk_template_names(value):
            if name.startswith(OUTPUT_REFERENCE_PREFIX):
                if name not in seen_references:
                    seen_references.add(name)
                    references.append(name)
                continue
            if name in visited_variables:
                continue
            visited_variables.add(name)
            resolved = _lookup_static_variable(
                name,
                task,
                environment_values=environment_values,
                secret_names=secret_names,
                global_variables=global_variables,
            )
            if resolved is _MISSING_STATIC or resolved is _UNKNOWN_STATIC:
                continue
            visit(resolved)

    for value in _request_template_values(task):
        visit(value)
    return references


def _unknown_output_reference_error(
    reference: str, task_id: str, tasks: list[TaskSpec]
) -> ConfigError:
    body = reference[len(OUTPUT_REFERENCE_PREFIX) :]
    matches = [task for task in tasks if body.startswith(f"{task.task_id}.")]
    matches.sort(key=lambda task: len(task.task_id), reverse=True)
    if matches:
        target = matches[0]
        output_name = body[len(target.task_id) + 1 :]
        available = sorted(target.request.extract)
        available_text = ", ".join(available) if available else "none"
        return ConfigError(
            f"Request {task_id!r} references output {output_name!r} of task "
            f"{target.task_id!r}, but that task declares no such output "
            f"(available outputs: {available_text})"
        )
    return ConfigError(
        f"Request {task_id!r} references unknown task output {reference!r}"
    )


def _resolve_task_references(
    tasks: list[TaskSpec],
    *,
    config: ProjectConfig,
    environment_values: Mapping[str, Any] | None = None,
    secret_names: set[str] | None = None,
) -> None:
    """Validate qualified output references and infer dependency edges.

    ``{{tasks.<task_id>.<output>}}`` references are validated against enabled
    tasks' declared ``extract`` outputs.  When ``infer_dependencies`` is true,
    each referenced producer becomes a graph edge unless already declared.
    """

    env_values = environment_values or {}
    secrets = secret_names or set()
    _reject_reserved_variable_names(config.variables, "project variables")
    _reject_reserved_variable_names(env_values, "environment variables")
    _reject_reserved_variable_names(secrets, "environment secrets")
    for task in tasks:
        _reject_reserved_variable_names(
            task.collection_variables, f"collection {task.collection_name!r}"
        )
        _reject_reserved_variable_names(
            task.request.variables, f"request {task.task_id!r} variables"
        )
    registry: dict[str, tuple[str, str]] = {}
    task_order = {task.task_id: index for index, task in enumerate(tasks)}
    for task in tasks:
        for output_name in task.request.extract:
            reference = output_reference(task.task_id, output_name)
            existing = registry.get(reference)
            if existing is not None:
                raise ConfigError(
                    f"Ambiguous task output reference {reference!r} "
                    f"(tasks {existing[0]!r} and {task.task_id!r})"
                )
            registry[reference] = (task.task_id, output_name)

    for task in tasks:
        references = _collect_task_references(
            task,
            environment_values=env_values,
            secret_names=secrets,
            global_variables=config.variables,
        )
        producers: list[str] = []
        for reference in references:
            target = registry.get(reference)
            if target is None:
                raise _unknown_output_reference_error(reference, task.task_id, tasks)
            producer_id = target[0]
            if producer_id not in producers:
                producers.append(producer_id)
        explicit_ids = {dep.id for dep in task.depends_on}
        if not config.infer_dependencies:
            for producer_id in producers:
                if producer_id not in explicit_ids:
                    raise ConfigError(
                        f"Request {task.task_id!r} references an output of task "
                        f"{producer_id!r}, but infer_dependencies is disabled and "
                        f"{producer_id!r} is not listed in depends_on"
                    )
            continue
        for producer_id in sorted(producers, key=task_order.__getitem__):
            if producer_id in explicit_ids:
                continue
            task.depends_on.append(DependencySpec(id=producer_id, outputs={}))


def _load_tasks(
    root: Path,
    config: ProjectConfig,
    *,
    environment_values: Mapping[str, Any] | None = None,
    secret_names: set[str] | None = None,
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
                    collection_sensitive_fields=list(collection.sensitive_fields),
                    tags=tags,
                    depends_on=dependencies,
                    file=_relative_display(root, request_path),
                )
            )
    _resolve_task_references(
        tasks,
        config=config,
        environment_values=environment_values,
        secret_names=secret_names,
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
    environment_values = {name: entry.value for name, entry in env_entries.items()}
    secret_names = set(environment.secrets) if environment is not None else set()
    tasks = _load_tasks(
        root,
        config,
        environment_values=environment_values,
        secret_names=secret_names,
    )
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
    tasks = [task]
    _resolve_task_references(
        tasks,
        config=config,
        environment_values={name: entry.value for name, entry in env_entries.items()},
    )
    validate_dependencies(
        [item.task_id for item in tasks],
        {item.task_id: item.depends_on for item in tasks},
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


def _validate_verify_tls(root: Path, verify: bool | str | None, *, label: str) -> None:
    if not isinstance(verify, str):
        return
    try:
        path = resolve_project_path(root, verify, must_exist=True)
    except ConfigError as exc:
        raise ConfigError(f"{label}: invalid TLS CA bundle path: {exc.message}") from exc
    if not path.is_file():
        raise ConfigError(f"{label}: TLS CA bundle path is not a file: {verify}")


def _validate_script_paths(root: Path, request: RequestConfig, loader: object | None = None) -> None:
    from lyra.scripting.loader import ScriptLoader

    script_loader = loader if isinstance(loader, ScriptLoader) else None
    own_loader = None
    if script_loader is None and any(
        getattr(request.scripts, hook) is not None
        for hook in ("pre_request", "post_response", "test")
    ):
        own_loader = ScriptLoader(root)
        script_loader = own_loader
    try:
        for hook in ("pre_request", "post_response", "test"):
            ref = getattr(request.scripts, hook)
            if ref is None:
                continue
            resolve_project_path(root, ref.path)  # rejects escaping paths even for optional refs
            assert script_loader is not None
            script_loader.get_hook(
                ref.path,
                hook,
                optional=ref.optional,
                scope="validation",
            )
    finally:
        if own_loader is not None:
            own_loader.close()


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
        # Environment referenced by default must exist even when another env was selected.
        default = loaded.config.environments.default
        if default is not None and default not in environments:
            _load_environment_config(loaded.root, loaded.config, default)
    elif loaded.environment_name is not None:
        environments.append(loaded.environment_name)
    _validate_verify_tls(
        loaded.root, loaded.config.settings.verify_tls, label="project settings"
    )
    for task in loaded.tasks:
        _validate_verify_tls(
            loaded.root,
            task.request.request.verify_tls,
            label=f"request {task.task_id!r}",
        )
    from lyra.scripting.loader import ScriptLoader

    with ScriptLoader(loaded.root) as script_loader:
        for task in loaded.tasks:
            _validate_script_paths(loaded.root, task.request, script_loader)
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
    exclude_tags: str | list[str] | tuple[str, ...] | None = None,
    include_dependencies: bool = True,
) -> list[TaskSpec]:
    """Select tasks by include/exclude tag filters.

    ``--mode`` only expands to include tag names.  Include tags combine with
    AND (every tag must be present); exclude tags are a hard OR exclusion (any
    match removes the task).  Dependencies of selected tasks are included
    automatically unless a required dependency is excluded, in which case the
    dependent is dropped as well so the DAG remains executable and exclusions
    are never bypassed.
    """

    required = required_tags(mode, tags)
    excluded = normalize_tag_filter(exclude_tags)
    if not required and not excluded:
        return list(tasks)

    excluded_ids = {
        task.task_id for task in tasks if any(tag in task.tags for tag in excluded)
    }
    selected_ids = {
        task.task_id
        for task in tasks
        if all(tag in task.tags for tag in required)
        and task.task_id not in excluded_ids
    }
    if include_dependencies and selected_ids:
        by_id = {task.task_id: task for task in tasks}
        accepted: set[str] = set()
        for root_id in selected_ids:
            reachable: set[str] = {root_id}
            stack = [root_id]
            blocked = False
            while stack:
                current = stack.pop()
                if current in excluded_ids:
                    blocked = True
                    break
                for dep in by_id[current].depends_on:
                    if dep.id in by_id and dep.id not in reachable:
                        reachable.add(dep.id)
                        stack.append(dep.id)
            if not blocked:
                accepted.update(reachable)
        selected_ids = accepted
    if not selected_ids:
        filters: list[str] = []
        if required:
            filters.append("include: " + ", ".join(required))
        if excluded:
            filters.append("exclude: " + ", ".join(excluded))
        raise NoTasksSelectedError(
            "No requests matched the filter: " + "; ".join(filters)
        )
    return [task for task in tasks if task.task_id in selected_ids]
