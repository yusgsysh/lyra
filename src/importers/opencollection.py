"""Bruno OpenCollection (YAML) importer.

OpenCollection is the YAML-based collection format used by Bruno 4+.  A
collection directory contains ``opencollection.yml`` at its root, nested
``folder.yml`` files and ``.yml`` request/environment files.  This importer is
one-way: it writes the native ``version: "1"`` YAML project and a migration
report.  JavaScript is extracted verbatim, never executed or translated.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from lyra.config import AssertionSpec
from lyra.core.exceptions import ConfigError, ImportFailedError
from lyra.importers.base import (
    BaseImporter,
    ImportResult,
    MigrationReport,
    MigrationStatus,
    add_yaml_file,
    slugify,
    unique_slug,
)
from lyra.importers.bruno import convert_assertion
from lyra.utils.paths import load_yaml
from lyra.utils.redaction import is_sensitive_key

_CONFIG_NAMES = ("opencollection.yml", "opencollection.yaml")
_FOLDER_NAMES = ("folder.yml", "folder.yaml")
_ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_SCRIPT_HOOKS = {
    "before-request": "pre_request",
    "after-response": "post_response",
    "tests": "test",
}


def find_opencollection_config(root: Path) -> Path | None:
    """Return the collection root config file when ``root`` is OpenCollection."""

    for name in _CONFIG_NAMES:
        candidate = root / name
        if candidate.is_file():
            return candidate
    return None


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _description(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, Mapping):
        content = value.get("content")
        if isinstance(content, str):
            return content.strip() or None
    return None


def _add_multi(mapping: dict[str, Any], key: str, value: Any) -> None:
    if key in mapping:
        existing = mapping[key]
        if isinstance(existing, list):
            existing.append(value)
        else:
            mapping[key] = [existing, value]
    else:
        mapping[key] = value


def _typed_value(value: Any, *, source: str, name: str, report: MigrationReport) -> Any:
    """Convert an OpenCollection variable value (string or typed object)."""

    if value is None:
        return ""
    if isinstance(value, Mapping) and "type" in value:
        value_type = str(value.get("type") or "string").lower()
        raw = value.get("data")
        text = "" if raw is None else str(raw)
        if value_type == "string":
            return text
        if value_type == "number":
            try:
                return int(text)
            except ValueError:
                try:
                    return float(text)
                except ValueError:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "variables",
                        source,
                        f"Variable {name!r} has invalid number data {text!r}; kept as text",
                    )
                    return text
        if value_type == "boolean":
            if text.strip().lower() in ("true", "false"):
                return text.strip().lower() == "true"
            report.add(
                MigrationStatus.PARTIAL,
                "variables",
                source,
                f"Variable {name!r} has invalid boolean data {text!r}; kept as text",
            )
            return text
        if value_type == "null":
            return None
        if value_type == "object":
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                report.add(
                    MigrationStatus.PARTIAL,
                    "variables",
                    source,
                    f"Variable {name!r} has invalid object data; kept as text",
                )
                return text
        report.add(
            MigrationStatus.PARTIAL,
            "variables",
            source,
            f"Variable {name!r} has unknown type {value_type!r}; kept as text",
        )
        return text
    return value


def _load_mapping(path: Path) -> dict[str, Any]:
    try:
        data = load_yaml(path)
    except ConfigError as exc:
        raise ImportFailedError(str(exc.message)) from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ImportFailedError(f"{path.name} must contain a YAML mapping")
    return data


@dataclass
class _Settings:
    headers: dict[str, str] = field(default_factory=dict)
    auth: dict[str, Any] | None = None
    auth_defined: bool = False
    variables: dict[str, Any] = field(default_factory=dict)


@dataclass
class _PendingRequest:
    task_id: str
    rel_path: str
    collection_key: str
    seq: int
    name: str
    document: dict[str, Any]
    entry: dict[str, Any]
    raw_dependencies: list[str]
    extra_dependencies: list[str] = field(default_factory=list)


class OpenCollectionImporter(BaseImporter):
    source_format = "opencollection"

    def import_project(
        self, source: str | Path, *, project_name: str | None = None
    ) -> ImportResult:
        root = Path(source).resolve()
        if not root.is_dir():
            raise ImportFailedError(f"OpenCollection source is not a directory: {source}")
        config_path = find_opencollection_config(root)
        if config_path is None:
            raise ImportFailedError(
                f"Not an OpenCollection: {' or '.join(_CONFIG_NAMES)} was not found in {root}"
            )
        config = _load_mapping(config_path)
        config_rel = config_path.name
        info = config.get("info") if isinstance(config.get("info"), Mapping) else {}
        name = project_name or str(info.get("name") or root.name)
        report = MigrationReport(self.source_format, name)
        report.add(
            MigrationStatus.CONVERTED,
            "project",
            config_rel,
            f"OpenCollection '{name}' converted to native YAML project",
        )

        files: dict[str, str] = {}
        used_ids: set[str] = set()
        pending: list[_PendingRequest] = []
        folder_display: dict[str, str] = {}
        folder_descriptions: dict[str, str] = {}

        settings = self._apply_settings(
            _Settings(), config.get("request"), source=config_rel, prefix="collection", report=report
        )
        self._check_extra_fields(
            config,
            handled={"opencollection", "info", "request", "docs", "config", "extensions", "bundled", "items"},
            source=config_rel,
            report=report,
        )
        if config.get("items") not in (None, []):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "collection",
                config_rel,
                "Inline 'items' in opencollection.yml are not converted; use the directory-based collection layout",
            )

        self._walk(
            root=root,
            directory=root,
            rel_dir=Path("."),
            settings=settings,
            is_root=True,
            config_path=config_path,
            used_ids=used_ids,
            pending=pending,
            folder_display=folder_display,
            folder_descriptions=folder_descriptions,
            report=report,
        )

        # Environments: directory files and optional inline config.environments.
        env_docs: list[tuple[str, str, dict[str, Any]]] = []
        env_dir = root / "environments"
        if env_dir.is_dir() and not env_dir.is_symlink():
            for env_path in sorted(
                (
                    p
                    for p in env_dir.iterdir()
                    if p.is_file()
                    and not p.is_symlink()
                    and p.suffix.lower() in (".yml", ".yaml")
                ),
                key=lambda p: p.name,
            ):
                env_data = _load_mapping(env_path)
                env_docs.append(
                    (env_path.relative_to(root).as_posix(), env_path.stem, env_data)
                )
        env_config = config.get("config")
        if isinstance(env_config, Mapping) and env_config.get("environments") is not None:
            inline_envs = env_config.get("environments")
            if isinstance(inline_envs, list):
                for index, env_data in enumerate(inline_envs):
                    if isinstance(env_data, Mapping):
                        label = _as_text(env_data.get("name")) or f"environment-{index + 1}"
                        env_docs.append((f"{config_rel}#config.environments[{index}]", label, env_data))
                    else:
                        report.add(
                            MigrationStatus.UNSUPPORTED,
                            "environment",
                            f"{config_rel}#config.environments[{index}]",
                            "Malformed inline environment was skipped",
                        )
            else:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "environment",
                    f"{config_rel}#config.environments",
                    "config.environments is not an array and was skipped",
                )
        if isinstance(env_config, Mapping):
            self._check_extra_fields(
                env_config,
                handled={"environments"},
                source=f"{config_rel}#config",
                report=report,
            )

        used_env_slugs: set[str] = set()
        environment_names: list[str] = []
        for source_rel, fallback_name, env_data in env_docs:
            raw_name = str(env_data.get("name") or fallback_name)
            slug = unique_slug(slugify(fallback_name, fallback="environment"), used_env_slugs)
            env_doc = self._convert_environment(
                env_data, slug=slug, source=source_rel, report=report
            )
            add_yaml_file(files, f"environments/{slug}.yaml", env_doc)
            environment_names.append(slug)
            report.add(
                MigrationStatus.CONVERTED,
                "environment",
                source_rel,
                f"Environment '{raw_name}' converted to environments/{slug}.yaml",
            )

        default_env: str | None = None
        if environment_names:
            preferred = self._preferred_environment(config)
            if preferred:
                preferred_slug = slugify(preferred)
                if preferred_slug in environment_names:
                    default_env = preferred_slug
            if default_env is None:
                default_env = (
                    "development" if "development" in environment_names else environment_names[0]
                )

        # Resolve dependencies, mirroring the .bru importer.
        lookup: dict[str, str] = {}
        ambiguous: set[str] = set()
        for item in pending:
            rel_lower = item.rel_path.lower()
            no_suffix = rel_lower
            for suffix in (".yml", ".yaml"):
                if no_suffix.endswith(suffix):
                    no_suffix = no_suffix[: -len(suffix)]
                    break
            keys = {
                item.task_id.lower(),
                rel_lower,
                no_suffix,
                no_suffix.replace("/", "-"),
                slugify(no_suffix),
            }
            for key in keys:
                if key in lookup and lookup[key] != item.task_id:
                    ambiguous.add(key)
                else:
                    lookup[key] = item.task_id
        for key in ambiguous:
            lookup.pop(key, None)
        pending_ids = {item.task_id for item in pending}
        for item in pending:
            resolved: list[str] = []
            for raw_ref in item.raw_dependencies:
                ref = raw_ref.strip().strip("\"'")
                target = lookup.get(ref.lower()) or lookup.get(slugify(ref))
                if not target or target not in pending_ids:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "dependency",
                        item.rel_path,
                        f"Dependency reference {raw_ref!r} could not be resolved to an imported request and was omitted",
                        request_id=item.task_id,
                    )
                    continue
                if target == item.task_id:
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "dependency",
                        item.rel_path,
                        "Self-dependency was omitted",
                        request_id=item.task_id,
                    )
                    continue
                if target not in resolved:
                    resolved.append(target)
            all_deps = [*resolved, *item.extra_dependencies]
            if all_deps:
                item.entry["depends_on"] = all_deps

        # Group requests into collections exactly like the .bru importer.
        collections: dict[str, dict[str, Any]] = {}
        for item in sorted(pending, key=lambda r: (r.collection_key, r.seq, r.rel_path)):
            if item.collection_key not in collections:
                collection_doc: dict[str, Any] = {
                    "name": folder_display.get(
                        item.collection_key,
                        "Root" if item.collection_key == "root" else item.collection_key,
                    ),
                    "requests": [],
                }
                description = folder_descriptions.get(item.collection_key)
                if description:
                    collection_doc["description"] = description
                collections[item.collection_key] = collection_doc
            collections[item.collection_key]["requests"].append(item.entry)

        collection_refs: list[dict[str, str]] = []
        used_collection_slugs: set[str] = set()
        for key, collection in collections.items():
            base_slug = (
                "root"
                if key == "root"
                else slugify(key.split("/")[-1], fallback="collection")
            )
            slug = unique_slug(base_slug, used_collection_slugs)
            doc = {
                "version": "1",
                "name": collection["name"],
            }
            if collection.get("description"):
                doc["description"] = collection["description"]
            doc["requests"] = collection["requests"]
            add_yaml_file(files, f"collections/{slug}.yaml", doc)
            collection_refs.append(
                {"name": collection["name"], "file": f"collections/{slug}.yaml"}
            )

        for item in pending:
            add_yaml_file(files, f"requests/{item.task_id}.yaml", item.document)
            report.add(
                MigrationStatus.CONVERTED,
                "request",
                item.rel_path,
                f"Request converted to requests/{item.task_id}.yaml",
                request_id=item.task_id,
            )

        project_doc: dict[str, Any] = {
            "version": "1",
            "name": name,
            "settings": {"timeout": 30, "retry": {"attempts": 1, "delay": 0}},
            "collections": collection_refs,
        }
        project_description = _description(info.get("description")) or _description(config.get("docs"))
        if project_description:
            project_doc["description"] = project_description
        if default_env is not None:
            project_doc["environments"] = {"default": default_env}
        add_yaml_file(files, "project.yaml", project_doc)

        result = ImportResult(project_name=name, files=files, migration=report)
        result.finalize()
        return result

    @staticmethod
    def _preferred_environment(config: Mapping[str, Any]) -> str | None:
        extensions = config.get("extensions")
        if not isinstance(extensions, Mapping):
            return None
        bruno = extensions.get("bruno")
        if not isinstance(bruno, Mapping):
            return None
        presets = bruno.get("presets")
        if not isinstance(presets, Mapping):
            return None
        value = presets.get("defaultEnvironment")
        return _as_text(value) or None

    def _check_extra_fields(
        self,
        data: Mapping[str, Any],
        *,
        handled: set[str],
        source: str,
        report: MigrationReport,
    ) -> None:
        for key in data:
            if key in handled:
                continue
            report.add(
                MigrationStatus.UNSUPPORTED,
                "block",
                source,
                f"OpenCollection field {str(key)!r} has no native equivalent and was not converted",
            )

    # -- directory walk ---------------------------------------------------

    def _walk(
        self,
        *,
        root: Path,
        directory: Path,
        rel_dir: Path,
        settings: _Settings,
        is_root: bool,
        config_path: Path,
        used_ids: set[str],
        pending: list[_PendingRequest],
        folder_display: dict[str, str],
        folder_descriptions: dict[str, str],
        report: MigrationReport,
    ) -> None:
        current = settings
        config_file = config_path if is_root else None
        if not is_root:
            folder_path = next(
                (directory / name for name in _FOLDER_NAMES if (directory / name).is_file()),
                None,
            )
            if folder_path is not None:
                config_file = folder_path
                folder_data = _load_mapping(folder_path)
                folder_source = folder_path.relative_to(root).as_posix()
                info = folder_data.get("info") if isinstance(folder_data.get("info"), Mapping) else {}
                folder_name = str(info.get("name") or directory.name)
                top = rel_dir.parts[0]
                if len(rel_dir.parts) == 1:
                    folder_display[top] = folder_name
                    description = _description(info.get("description")) or _description(
                        folder_data.get("docs")
                    )
                    if description:
                        folder_descriptions[top] = description
                else:
                    folder_display.setdefault(top, rel_dir.parts[0])
                prefix = f"folder-{slugify(rel_dir.as_posix(), fallback='folder')}"
                current = self._apply_settings(
                    settings,
                    folder_data.get("request"),
                    source=folder_source,
                    prefix=prefix,
                    report=report,
                )
                self._check_extra_fields(
                    folder_data,
                    handled={"info", "request", "docs", "items"},
                    source=folder_source,
                    report=report,
                )
                if folder_data.get("items") not in (None, []):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "folder",
                        folder_source,
                        "Inline folder 'items' are not converted; use files inside the folder directory",
                    )
            elif len(rel_dir.parts) == 1:
                folder_display.setdefault(rel_dir.parts[0], rel_dir.parts[0])
        else:
            folder_display.setdefault("root", "Root")

        entries = sorted(directory.iterdir(), key=lambda p: p.name)
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if is_root and entry.name in ("environments", *_CONFIG_NAMES):
                continue
            if config_file is not None and entry.name == config_file.name:
                continue
            if entry.name in _FOLDER_NAMES:
                continue
            if entry.is_symlink():
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "file",
                    entry.relative_to(root).as_posix(),
                    "Symbolic link was not followed and was skipped",
                )
                continue
            if entry.is_dir():
                if find_opencollection_config(entry) is not None:
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "collection",
                        entry.relative_to(root).as_posix(),
                        "Nested OpenCollection directory was not imported; import it separately",
                    )
                    continue
                self._walk(
                    root=root,
                    directory=entry,
                    rel_dir=(rel_dir / entry.name) if rel_dir != Path(".") else Path(entry.name),
                    settings=current,
                    is_root=False,
                    config_path=config_path,
                    used_ids=used_ids,
                    pending=pending,
                    folder_display=folder_display,
                    folder_descriptions=folder_descriptions,
                    report=report,
                )
            elif entry.is_file() and entry.suffix.lower() in (".yml", ".yaml"):
                rel_path = entry.relative_to(root).as_posix()
                no_suffix = rel_path
                if no_suffix.lower().endswith((".yml", ".yaml")):
                    no_suffix = no_suffix.rsplit(".", 1)[0]
                base = slugify(no_suffix, fallback="request")
                if base and base[0].isdigit():
                    base = f"req-{base}"
                task_id = base
                if task_id in used_ids:
                    suffix = 2
                    while f"{base}-{suffix}" in used_ids:
                        suffix += 1
                    task_id = f"{base}-{suffix}"
                used_ids.add(task_id)
                if rel_dir == Path("."):
                    collection_key = "root"
                else:
                    collection_key = rel_dir.parts[0]
                    folder_display.setdefault(collection_key, collection_key)
                item = self._parse_request(
                    entry=entry,
                    root=root,
                    rel_path=rel_path,
                    settings=current,
                    task_id=task_id,
                    collection_key=collection_key,
                    report=report,
                )
                if item is not None:
                    pending.append(item)

    # -- collection/folder defaults --------------------------------------

    def _apply_settings(
        self,
        base: _Settings,
        raw: Any,
        *,
        source: str,
        prefix: str,
        report: MigrationReport,
    ) -> _Settings:
        settings = replace(
            base,
            headers=dict(base.headers),
            variables=dict(base.variables),
        )
        if raw is None:
            return settings
        if not isinstance(raw, Mapping):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "settings",
                source,
                "Request defaults block is not a mapping and was skipped",
            )
            return settings
        headers = raw.get("headers")
        if isinstance(headers, list):
            for entry in headers:
                if not isinstance(entry, Mapping):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "headers",
                        source,
                        "Malformed header entry was skipped",
                    )
                    continue
                name = _as_text(entry.get("name")).strip()
                if not name:
                    continue
                if entry.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "headers",
                        source,
                        f"Disabled header {name!r} was skipped",
                    )
                    continue
                value = _as_text(entry.get("value"))
                for existing in list(settings.headers):
                    if existing.lower() == name.lower():
                        del settings.headers[existing]
                settings.headers[name] = value
        elif headers is not None:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "headers",
                source,
                "Headers field is not an array and was skipped",
            )

        variables = raw.get("variables")
        if isinstance(variables, list):
            for entry in variables:
                if not isinstance(entry, Mapping):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "variables",
                        source,
                        "Malformed variable entry was skipped",
                    )
                    continue
                var_name = _as_text(entry.get("name")).strip()
                if not var_name:
                    continue
                if entry.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "variables",
                        source,
                        f"Disabled variable {var_name!r} was skipped",
                    )
                    continue
                if entry.get("secret") is True:
                    report.add(
                        MigrationStatus.MANUAL,
                        "secret",
                        source,
                        f"Secret variable {var_name!r} in request defaults was not copied; "
                        "declare it in an environment or request secrets instead",
                    )
                    continue
                settings.variables[var_name] = _typed_value(
                    entry.get("value"), source=source, name=var_name, report=report
                )
        elif variables is not None:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "variables",
                source,
                "Variables field is not an array and was skipped",
            )

        if "auth" in raw and raw.get("auth") is not None:
            auth, defined = self._parse_auth(
                raw.get("auth"), source=source, report=report, request_id=None
            )
            if defined:
                settings.auth = auth
                settings.auth_defined = True

        self._extract_scripts(
            raw.get("scripts"),
            prefix=prefix,
            source=source,
            report=report,
            request_id=None,
        )

        unknown = {
            key
            for key in raw
            if key not in {"headers", "variables", "auth", "scripts", "metadata"}
        }
        for key in sorted(unknown):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "block",
                source,
                f"Request default {key!r} has no native equivalent and was not converted",
            )
        if raw.get("metadata") not in (None, []):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "block",
                source,
                "gRPC metadata in request defaults has no native equivalent and was not converted",
            )
        return settings

    # -- request parsing --------------------------------------------------

    def _parse_request(
        self,
        *,
        entry: Path,
        root: Path,
        rel_path: str,
        settings: _Settings,
        task_id: str,
        collection_key: str,
        report: MigrationReport,
    ) -> _PendingRequest | None:
        data = _load_mapping(entry)
        info = data.get("info") if isinstance(data.get("info"), Mapping) else {}
        request_type = str(info.get("type") or "http").strip().lower()
        if request_type == "http":
            details = data.get("http")
        elif request_type == "graphql":
            details = data.get("graphql")
        else:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                rel_path,
                f"Request type {request_type!r} is not supported natively and was not imported",
                request_id=task_id,
            )
            return None
        if not isinstance(details, Mapping):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                rel_path,
                f"Request has no {request_type!r} configuration block and was not imported",
                request_id=task_id,
            )
            return None

        name = _as_text(info.get("name")).strip() or entry.stem
        try:
            seq = int(info.get("seq", 1000000))
        except (TypeError, ValueError):
            seq = 1000000
        raw_tags = info.get("tags")
        tags: list[str] = []
        if isinstance(raw_tags, list):
            for tag in raw_tags:
                cleaned = _as_text(tag).strip().lower()
                if cleaned:
                    tags.append(cleaned)
        elif raw_tags is not None:
            report.add(
                MigrationStatus.PARTIAL,
                "tags",
                rel_path,
                "Tags field is not an array and was ignored",
                request_id=task_id,
            )
        raw_dependencies: list[str] = []
        for key in ("dependsOn", "depends_on"):
            raw_dep = info.get(key)
            if isinstance(raw_dep, str):
                raw_dependencies.extend(tag.strip() for tag in raw_dep.split(",") if tag.strip())
            elif isinstance(raw_dep, list):
                raw_dependencies.extend(_as_text(tag).strip() for tag in raw_dep if _as_text(tag).strip())
        top_dep = data.get("depends_on")
        if isinstance(top_dep, list):
            raw_dependencies.extend(_as_text(tag).strip() for tag in top_dep if _as_text(tag).strip())

        url = _as_text(details.get("url")).strip()
        if not url:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                rel_path,
                "Request has no URL and was not imported",
                request_id=task_id,
            )
            return None
        method = _as_text(details.get("method")).strip().upper() or (
            "POST" if request_type == "graphql" else "GET"
        )
        if method not in _ALLOWED_METHODS:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                rel_path,
                f"HTTP method {method!r} is not supported natively and the request was skipped",
                request_id=task_id,
            )
            return None

        # Headers (inherited + request).
        headers = dict(settings.headers)
        raw_headers = details.get("headers")
        if isinstance(raw_headers, list):
            for item in raw_headers:
                if not isinstance(item, Mapping):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "headers",
                        rel_path,
                        "Malformed header entry was skipped",
                        request_id=task_id,
                    )
                    continue
                header_name = _as_text(item.get("name")).strip()
                if not header_name:
                    continue
                if item.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "headers",
                        rel_path,
                        f"Disabled header {header_name!r} was skipped",
                        request_id=task_id,
                    )
                    continue
                for existing in list(headers):
                    if existing.lower() == header_name.lower():
                        del headers[existing]
                headers[header_name] = _as_text(item.get("value"))
        elif raw_headers is not None:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "headers",
                rel_path,
                "Request headers field is not an array and was skipped",
                request_id=task_id,
            )

        # Query and path parameters.
        params: dict[str, Any] = {}
        query_entries: list[Mapping[str, Any]] | None = None
        raw_params = details.get("params")
        if isinstance(raw_params, list):
            path_params: list[Mapping[str, Any]] = []
            query_entries = []
            for item in raw_params:
                if not isinstance(item, Mapping):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "params",
                        rel_path,
                        "Malformed parameter entry was skipped",
                        request_id=task_id,
                    )
                    continue
                param_type = _as_text(item.get("type") or "query").strip().lower()
                if param_type == "path":
                    path_params.append(item)
                elif param_type == "query":
                    query_entries.append(item)
                else:
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "params",
                        rel_path,
                        f"Parameter with unknown type {param_type!r} was skipped",
                        request_id=task_id,
                    )
            for item in path_params:
                key = _as_text(item.get("name")).strip()
                if not key:
                    continue
                if item.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "url",
                        rel_path,
                        f"Disabled URL path parameter {key!r} was skipped",
                        request_id=task_id,
                    )
                    continue
                value = _as_text(item.get("value"))
                if value == "":
                    continue
                pattern = r"(?<![A-Za-z0-9_]):" + re.escape(key) + r"(?![A-Za-z0-9_])"
                url = re.sub(pattern, lambda _match, replacement=value: replacement, url)

        if query_entries:
            parts = urlsplit(url)
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", parts.fragment))
            for raw_key, raw_value in parse_qsl(parts.query, keep_blank_values=True):
                _add_multi(params, raw_key, raw_value)
            for item in query_entries:
                key = _as_text(item.get("name")).strip()
                if not key:
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "params",
                        rel_path,
                        "Query parameter without a name was skipped",
                        request_id=task_id,
                    )
                    continue
                if item.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "params",
                        rel_path,
                        f"Disabled query parameter {key!r} was skipped",
                        request_id=task_id,
                    )
                    continue
                _add_multi(params, key, _as_text(item.get("value")))
        elif raw_params is not None:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "params",
                rel_path,
                "Request params field is not an array and was skipped",
                request_id=task_id,
            )

        # Remaining :path placeholders become {{variable}} templates.
        parts = urlsplit(url)
        unresolved = re.findall(r"(?<=/):([A-Za-z_][A-Za-z0-9_]*)", parts.path)
        if unresolved:
            new_path = re.sub(
                r"(?<=/):([A-Za-z_][A-Za-z0-9_]*)",
                lambda match: "{{" + match.group(1) + "}}",
                parts.path,
            )
            url = urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))
            report.add(
                MigrationStatus.PARTIAL,
                "url",
                rel_path,
                "Path variable(s) converted to {{variable}} placeholders: "
                + ", ".join(f":{item}" for item in dict.fromkeys(unresolved))
                + ". Define these variables in the environment or request.",
                request_id=task_id,
            )

        # Request variables (runtime.variables overrides inherited defaults).
        runtime = data.get("runtime") if isinstance(data.get("runtime"), Mapping) else {}
        variables: dict[str, Any] = dict(settings.variables)
        raw_variables = runtime.get("variables")
        if isinstance(raw_variables, list):
            for item in raw_variables:
                if not isinstance(item, Mapping):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "variables",
                        rel_path,
                        "Malformed runtime variable entry was skipped",
                        request_id=task_id,
                    )
                    continue
                var_name = _as_text(item.get("name")).strip()
                if not var_name:
                    continue
                if item.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "variables",
                        rel_path,
                        f"Disabled variable {var_name!r} was skipped",
                        request_id=task_id,
                    )
                    continue
                if item.get("secret") is True:
                    report.add(
                        MigrationStatus.MANUAL,
                        "secret",
                        rel_path,
                        f"Secret variable {var_name!r} was not copied; provide it through secrets",
                        request_id=task_id,
                    )
                    continue
                variables[var_name] = _typed_value(
                    item.get("value"),
                    source=rel_path,
                    name=var_name,
                    report=report,
                )
        elif raw_variables is not None:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "variables",
                rel_path,
                "Runtime variables field is not an array and was skipped",
                request_id=task_id,
            )

        # Body.
        if request_type == "graphql":
            body = self._parse_graphql_body(details.get("body"), rel_path=rel_path, task_id=task_id, report=report)
        else:
            body = self._parse_body(
                details.get("body"),
                rel_path=rel_path,
                task_id=task_id,
                prefix=task_id,
                report=report,
            )

        # Auth.
        auth = settings.auth if settings.auth_defined else None
        if "auth" in details and details.get("auth") is not None:
            parsed_auth, defined = self._parse_auth(
                details.get("auth"), source=rel_path, report=report, request_id=task_id
            )
            if defined:
                auth = parsed_auth

        # Assertions.
        assertions: list[dict[str, Any]] = []
        raw_assertions = runtime.get("assertions")
        if raw_assertions is not None:
            if isinstance(raw_assertions, list):
                for index, item in enumerate(raw_assertions):
                    if not isinstance(item, Mapping):
                        report.add(
                            MigrationStatus.UNSUPPORTED,
                            "assertion",
                            rel_path,
                            f"Malformed assertion[{index}] was skipped",
                            request_id=task_id,
                        )
                        continue
                    if item.get("disabled") is True:
                        report.add(
                            MigrationStatus.PARTIAL,
                            "assertion",
                            rel_path,
                            f"Disabled assertion {index + 1} was skipped",
                            request_id=task_id,
                        )
                        continue
                    expression = _as_text(item.get("expression")).strip()
                    operator = _as_text(item.get("operator")).strip()
                    if not expression or not operator:
                        report.add(
                            MigrationStatus.UNSUPPORTED,
                            "assertion",
                            rel_path,
                            f"Assertion {index + 1} is missing expression or operator",
                            request_id=task_id,
                        )
                        continue
                    raw_value = item.get("value")
                    if isinstance(raw_value, str):
                        argument = raw_value
                    elif raw_value is None:
                        argument = ""
                    else:
                        argument = json.dumps(raw_value, ensure_ascii=False)
                    assertion = convert_assertion(expression, operator.lower(), argument)
                    if isinstance(assertion, str):
                        report.add(
                            MigrationStatus.UNSUPPORTED,
                            "assertion",
                            rel_path,
                            f"Assertion {expression} {operator} {argument!r} was not converted: {assertion}",
                            request_id=task_id,
                        )
                        continue
                    try:
                        AssertionSpec.model_validate(assertion)
                    except Exception as exc:  # pydantic ValidationError
                        report.add(
                            MigrationStatus.UNSUPPORTED,
                            "assertion",
                            rel_path,
                            f"Assertion {expression} {operator} {argument!r} could not be represented natively: {exc}",
                            request_id=task_id,
                        )
                        continue
                    assertions.append(assertion)
            else:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "assertion",
                    rel_path,
                    "Runtime assertions field is not an array and was skipped",
                    request_id=task_id,
                )
        if runtime.get("actions") not in (None, []):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "block",
                rel_path,
                "Runtime actions have no native equivalent; recreate them in Python hooks",
                request_id=task_id,
            )
        for key in runtime:
            if key not in {"variables", "scripts", "assertions", "actions"}:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "block",
                    rel_path,
                    f"Runtime field {str(key)!r} has no native equivalent and was not converted",
                    request_id=task_id,
                )

        # Scripts (extracted as JavaScript artifacts).
        self._extract_scripts(
            runtime.get("scripts"),
            prefix=task_id,
            source=rel_path,
            report=report,
            request_id=task_id,
        )

        # Request settings.
        request_spec: dict[str, Any] = {"method": method, "url": url}
        if params:
            request_spec["params"] = params
        if headers:
            request_spec["headers"] = headers
        if body is not None:
            request_spec["body"] = body
        if auth is not None:
            request_spec["auth"] = auth
        skipped_setting_keys: list[str] = []
        raw_settings = data.get("settings")
        if isinstance(raw_settings, Mapping):
            follow_redirects = raw_settings.get("followRedirects")
            if isinstance(follow_redirects, bool):
                request_spec["follow_redirects"] = follow_redirects
            elif follow_redirects not in (None, "inherit"):
                skipped_setting_keys.append("followRedirects")
            timeout = raw_settings.get("timeout")
            if isinstance(timeout, (int, float)) and not isinstance(timeout, bool):
                if timeout > 0:
                    request_spec["timeout"] = timeout / 1000
                else:
                    skipped_setting_keys.append("timeout")
            elif timeout not in (None, "inherit"):
                skipped_setting_keys.append("timeout")
            for key in raw_settings:
                if key not in {"followRedirects", "timeout"}:
                    skipped_setting_keys.append(str(key))
        elif raw_settings is not None:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "settings",
                rel_path,
                "Request settings field is not a mapping and was skipped",
                request_id=task_id,
            )
        if skipped_setting_keys:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "settings",
                rel_path,
                "Request setting(s) not converted: " + ", ".join(dict.fromkeys(skipped_setting_keys)),
                request_id=task_id,
            )

        description_parts: list[str] = []
        for candidate in (
            _description(data.get("docs")),
            _description(info.get("description")),
        ):
            if candidate and candidate not in description_parts:
                description_parts.append(candidate)
        description = "\n\n".join(description_parts) or None

        handled_top = {
            "info",
            "http",
            "graphql",
            "runtime",
            "settings",
            "docs",
            "depends_on",
        }
        for key in data:
            if key not in handled_top:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "block",
                    rel_path,
                    f"Request field {str(key)!r} has no native equivalent and was not converted",
                    request_id=task_id,
                )
        for key in info:
            if key not in {"name", "type", "seq", "tags", "description", "dependsOn", "depends_on"}:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "block",
                    rel_path,
                    f"Request info field {str(key)!r} has no native equivalent and was not converted",
                    request_id=task_id,
                )

        document: dict[str, Any] = {
            "version": "1",
            "id": task_id,
            "name": name,
        }
        if description:
            document["description"] = description
        if tags:
            document["tags"] = tags
        if variables:
            document["variables"] = variables
        document["request"] = request_spec
        if assertions:
            document["assertions"] = assertions

        collection_entry: dict[str, Any] = {
            "id": task_id,
            "file": f"requests/{task_id}.yaml",
        }
        return _PendingRequest(
            task_id=task_id,
            rel_path=rel_path,
            collection_key=collection_key,
            seq=seq,
            name=name,
            document=document,
            entry=collection_entry,
            raw_dependencies=raw_dependencies,
        )

    # -- body -------------------------------------------------------------

    def _parse_graphql_body(
        self,
        raw_body: Any,
        *,
        rel_path: str,
        task_id: str,
        report: MigrationReport,
    ) -> dict[str, Any] | None:
        if raw_body is None:
            return None
        if isinstance(raw_body, list):
            variants = [item for item in raw_body if isinstance(item, Mapping)]
            selected = next((item for item in variants if item.get("selected") is True), None)
            if selected is None and variants:
                selected = variants[0]
            if len(variants) > 1:
                report.add(
                    MigrationStatus.PARTIAL,
                    "body",
                    rel_path,
                    "Multiple GraphQL body variants found; only the selected/first variant was converted",
                    request_id=task_id,
                )
            raw_body = selected.get("body") if selected else None
        if not isinstance(raw_body, Mapping):
            return None
        query = _as_text(raw_body.get("query"))
        if not query.strip():
            return None
        variables: Any = {}
        raw_variables = raw_body.get("variables")
        if isinstance(raw_variables, str) and raw_variables.strip():
            try:
                variables = json.loads(raw_variables)
            except json.JSONDecodeError as exc:
                report.add(
                    MigrationStatus.PARTIAL,
                    "body",
                    rel_path,
                    f"GraphQL variables were not valid JSON ({exc.msg}); imported with empty variables",
                    request_id=task_id,
                )
                variables = {}
        elif isinstance(raw_variables, Mapping):
            variables = dict(raw_variables)
        return {"json": {"query": query.strip(), "variables": variables}}

    def _parse_body(
        self,
        raw_body: Any,
        *,
        rel_path: str,
        task_id: str,
        prefix: str,
        report: MigrationReport,
    ) -> dict[str, Any] | None:
        if raw_body is None:
            return None
        if isinstance(raw_body, list):
            variants = [item for item in raw_body if isinstance(item, Mapping)]
            selected = next((item for item in variants if item.get("selected") is True), None)
            if selected is None and variants:
                selected = variants[0]
            if len(variants) > 1:
                report.add(
                    MigrationStatus.PARTIAL,
                    "body",
                    rel_path,
                    "Multiple body variants found; only the selected/first variant was converted",
                    request_id=task_id,
                )
            raw_body = selected.get("body") if selected else None
        if raw_body is None:
            return None
        if not isinstance(raw_body, Mapping):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "body",
                rel_path,
                "Request body is not an object and was skipped",
                request_id=task_id,
            )
            return None
        body_type = _as_text(raw_body.get("type")).strip().lower()
        data = raw_body.get("data")
        if body_type == "json":
            if data is None:
                return None
            raw = _as_text(data)
            if not raw.strip():
                return None
            try:
                return {"json": json.loads(raw)}
            except json.JSONDecodeError as exc:
                report.add(
                    MigrationStatus.PARTIAL,
                    "body",
                    rel_path,
                    f"JSON body could not be parsed ({exc.msg}); preserved as raw text",
                    request_id=task_id,
                )
                return {"raw": raw, "content_type": "application/json"}
        if body_type in ("text", "xml"):
            if data is None:
                return None
            raw = _as_text(data)
            if not raw.strip():
                return None
            content_type = "text/plain" if body_type == "text" else "application/xml"
            return {"raw": raw, "content_type": content_type}
        if body_type == "sparql":
            raw = _as_text(data).strip()
            if raw:
                artifact = f"migration/scripts/{prefix}.body_sparql.txt"
                report.add_artifact(
                    artifact,
                    raw + "\n",
                    source=rel_path,
                    category="body",
                    message="SPARQL body has no native equivalent; original content extracted for manual migration",
                    status=MigrationStatus.UNSUPPORTED,
                    request_id=task_id,
                )
            return None
        if body_type == "form-urlencoded":
            if isinstance(data, Mapping):
                entries = [
                    {"name": key, "value": value} for key, value in data.items()
                ]
            elif isinstance(data, list):
                entries = data
            else:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "body",
                    rel_path,
                    "Form URL-encoded body data is malformed and was skipped",
                    request_id=task_id,
                )
                return None
            form: dict[str, Any] = {}
            for item in entries:
                if not isinstance(item, Mapping):
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        rel_path,
                        "Malformed form field was skipped",
                        request_id=task_id,
                    )
                    continue
                key = _as_text(item.get("name")).strip()
                if not key:
                    continue
                if item.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        rel_path,
                        f"Disabled form field {key!r} was skipped",
                        request_id=task_id,
                    )
                    continue
                _add_multi(form, key, _as_text(item.get("value")))
            return {"form": form} if form else None
        if body_type == "multipart-form":
            if not isinstance(data, list):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "body",
                    rel_path,
                    "Multipart form body data is malformed and was skipped",
                    request_id=task_id,
                )
                return None
            multipart: dict[str, Any] = {}
            for item in data:
                if not isinstance(item, Mapping):
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        rel_path,
                        "Malformed multipart field was skipped",
                        request_id=task_id,
                    )
                    continue
                key = _as_text(item.get("name")).strip()
                if not key:
                    continue
                if item.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        rel_path,
                        f"Disabled multipart field {key!r} was skipped",
                        request_id=task_id,
                    )
                    continue
                part_type = _as_text(item.get("type") or "text").strip().lower()
                value = item.get("value")
                if part_type == "file":
                    file_values = value if isinstance(value, list) else [value]
                    for file_value in file_values:
                        if not isinstance(file_value, str) or not file_value.strip():
                            report.add(
                                MigrationStatus.UNSUPPORTED,
                                "body",
                                rel_path,
                                f"Multipart file field {key!r} has an empty file reference and was skipped",
                                request_id=task_id,
                            )
                            continue
                        part: dict[str, Any] = {"file": file_value}
                        content_type = _as_text(item.get("contentType")).strip()
                        if content_type:
                            part["content_type"] = content_type
                        _add_multi(multipart, key, part)
                else:
                    _add_multi(multipart, key, _as_text(value))
            return {"multipart": multipart} if multipart else None
        if body_type == "file":
            variants = data if isinstance(data, list) else [data]
            valid = [item for item in variants if isinstance(item, Mapping)]
            if not valid:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "body",
                    rel_path,
                    "File body has no file configuration and was skipped",
                    request_id=task_id,
                )
                return None
            selected = next((item for item in valid if item.get("selected") is True), valid[0])
            if len(valid) > 1:
                report.add(
                    MigrationStatus.PARTIAL,
                    "body",
                    rel_path,
                    "Multiple file body variants found; only the selected/first variant was converted",
                    request_id=task_id,
                )
            file_path = _as_text(selected.get("filePath")).strip()
            if not file_path:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "body",
                    rel_path,
                    "File body variant has no filePath and was skipped",
                    request_id=task_id,
                )
                return None
            result: dict[str, Any] = {"file": file_path}
            content_type = _as_text(selected.get("contentType")).strip()
            if content_type:
                result["content_type"] = content_type
            return result
        if body_type in ("", "none"):
            return None
        report.add(
            MigrationStatus.UNSUPPORTED,
            "body",
            rel_path,
            f"OpenCollection body type {body_type!r} is not supported and was skipped",
            request_id=task_id,
        )
        return None

    # -- auth -------------------------------------------------------------

    def _parse_auth(
        self,
        raw: Any,
        *,
        source: str,
        report: MigrationReport,
        request_id: str | None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Return ``(auth_config_or_None, explicitly_defined)``."""

        if isinstance(raw, str):
            value = raw.strip().lower()
            if value in ("inherit", ""):
                return None, False
            if value == "none":
                return None, True
            report.add(
                MigrationStatus.UNSUPPORTED,
                "auth",
                source,
                f"Auth value {raw!r} is not supported natively; configure authentication manually",
                request_id=request_id,
            )
            return None, True
        if not isinstance(raw, Mapping):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "auth",
                source,
                "Malformed auth object was ignored",
                request_id=request_id,
            )
            return None, True
        auth_type = _as_text(raw.get("type")).strip().lower()
        if not auth_type:
            return None, False
        if auth_type in ("inherit", "none"):
            return None, auth_type == "none"
        if auth_type == "basic":
            return (
                {
                    "type": "basic",
                    "username": _as_text(raw.get("username")),
                    "password": _as_text(raw.get("password")),
                },
                True,
            )
        if auth_type == "bearer":
            token = _as_text(raw.get("token"))
            if not token:
                report.add(
                    MigrationStatus.PARTIAL,
                    "auth",
                    source,
                    "Bearer auth has no token; authentication was omitted",
                    request_id=request_id,
                )
                return None, True
            return {"type": "bearer", "token": token}, True
        if auth_type == "apikey":
            key = _as_text(raw.get("key")).strip()
            value = _as_text(raw.get("value"))
            placement = _as_text(raw.get("placement") or "header").strip().lower()
            if placement not in ("header", "query"):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "auth",
                    source,
                    f"API key placement {placement!r} is not supported; authentication was omitted",
                    request_id=request_id,
                )
                return None, True
            if not key or not value:
                report.add(
                    MigrationStatus.PARTIAL,
                    "auth",
                    source,
                    "API key auth is missing key or value; authentication was omitted",
                    request_id=request_id,
                )
                return None, True
            return {"type": "api_key", "key": key, "value": value, "in": placement}, True
        report.add(
            MigrationStatus.UNSUPPORTED,
            "auth",
            source,
            f"Auth type {auth_type!r} is not supported natively; configure authentication manually",
            request_id=request_id,
        )
        return None, True

    # -- scripts ----------------------------------------------------------

    def _extract_scripts(
        self,
        scripts: Any,
        *,
        prefix: str,
        source: str,
        report: MigrationReport,
        request_id: str | None,
    ) -> None:
        if scripts is None:
            return
        if not isinstance(scripts, list):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "javascript",
                source,
                "Scripts field is not an array and was skipped",
                request_id=request_id,
            )
            return
        for index, item in enumerate(scripts):
            if not isinstance(item, Mapping):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "javascript",
                    source,
                    f"Malformed script[{index}] was skipped",
                    request_id=request_id,
                )
                continue
            script_type = _as_text(item.get("type")).strip().lower()
            code = _as_text(item.get("code")).strip("\n")
            if not code.strip():
                continue
            hook = _SCRIPT_HOOKS.get(script_type)
            label = script_type or "script"
            if hook is None:
                hook = slugify(script_type, fallback="script").replace("-", "_")
                message = (
                    f"OpenCollection script type {label!r} has no direct lifecycle mapping; "
                    "extracted for manual migration"
                )
            else:
                message = (
                    f"OpenCollection JavaScript {label!r} script was extracted for hook {hook!r}; "
                    "it was not executed or translated. Rewrite it in Python and wire it under scripts."
                )
            artifact = f"migration/scripts/{prefix}.{hook}.js"
            report.add_artifact(
                artifact,
                code + "\n",
                source=source,
                category="javascript",
                message=message,
                status=MigrationStatus.MANUAL,
                request_id=request_id,
            )

    # -- environments -----------------------------------------------------

    def _convert_environment(
        self,
        data: Mapping[str, Any],
        *,
        slug: str,
        source: str,
        report: MigrationReport,
    ) -> dict[str, Any]:
        variables: dict[str, Any] = {}
        secrets: dict[str, Any] = {}
        raw_variables = data.get("variables")
        if isinstance(raw_variables, list):
            for item in raw_variables:
                if not isinstance(item, Mapping):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "variables",
                        source,
                        "Malformed environment variable entry was skipped",
                    )
                    continue
                name = _as_text(item.get("name")).strip()
                if not name:
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "variables",
                        source,
                        "Environment variable without a name was skipped",
                    )
                    continue
                if item.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "variables",
                        source,
                        f"Disabled environment variable {name!r} was skipped",
                    )
                    continue
                if item.get("secret") is True:
                    if not re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*$", name):
                        report.add(
                            MigrationStatus.UNSUPPORTED,
                            "secret",
                            source,
                            f"Secret name {name!r} is not a valid identifier and was not converted",
                        )
                        continue
                    secrets[name] = {"source": "environment", "key": name}
                    report.add(
                        MigrationStatus.MANUAL,
                        "secret",
                        source,
                        f"Secret variable {name!r} was declared but its value was not copied. "
                        f"Set environment variable {name!r} (or switch the secret source to "
                        "'encrypted' after running 'lyra secrets init/set').",
                    )
                    continue
                converted = _typed_value(
                    item.get("value"), source=source, name=name, report=report
                )
                variables[name] = converted
                if converted not in (None, "") and is_sensitive_key(name):
                    report.add(
                        MigrationStatus.MANUAL,
                        "secret",
                        source,
                        f"Environment variable {name!r} has a credential-like name but was not "
                        f"marked as secret in OpenCollection, so its value was copied into the "
                        f"generated YAML in plaintext. Move it to an environment secret or "
                        f"'lyra secrets' before committing the project.",
                    )
        elif raw_variables is not None:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "variables",
                source,
                "Environment variables field is not an array and was skipped",
            )
        if data.get("extends"):
            report.add(
                MigrationStatus.PARTIAL,
                "environment",
                source,
                f"Environment extends {data.get('extends')!r}; inheritance was not resolved, only this file's variables were imported",
            )
        if data.get("externalSecrets") not in (None, {}):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "secret",
                source,
                "External secret providers have no native equivalent and were not converted",
            )
        if data.get("dotEnvFilePath"):
            report.add(
                MigrationStatus.MANUAL,
                "environment",
                source,
                f"dotEnvFilePath {data.get('dotEnvFilePath')!r} was not copied; configure 'env_file' on the environment if needed",
            )
        if data.get("clientCertificates") not in (None, []):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "environment",
                source,
                "Environment client certificates have no native equivalent and were not converted",
            )
        description = _description(data.get("description"))
        doc: dict[str, Any] = {"version": "1", "name": slug}
        if description:
            doc["description"] = description
        if variables:
            doc["variables"] = variables
        if secrets:
            doc["secrets"] = secrets
        return doc


__all__ = ["OpenCollectionImporter", "find_opencollection_config"]
