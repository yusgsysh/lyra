"""Bruno collection importer.

Parses ``bruno.json``, ``.bru`` request/folder/environment files and converts
convertible parts to the native YAML format.  JavaScript is never executed or
translated: original blocks are extracted to ``migration/scripts`` and listed
in the migration report for manual rewriting in Python.
"""

from __future__ import annotations

import json
import re
import textwrap
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lyra.config import AssertionSpec
from lyra.core.exceptions import ImportFailedError
from lyra.importers.base import (
    BaseImporter,
    ImportResult,
    MigrationReport,
    MigrationStatus,
    add_yaml_file,
    reject_unsupported_encoding,
    slugify,
    unique_slug,
)
from lyra.utils.redaction import is_sensitive_key

_METHOD_BLOCKS = {
    "get": "GET",
    "post": "POST",
    "put": "PUT",
    "patch": "PATCH",
    "delete": "DELETE",
    "head": "HEAD",
    "options": "OPTIONS",
}

_BODY_BLOCK_BY_MODE = {
    "json": "body:json",
    "text": "body:text",
    "xml": "body:xml",
    "formurlencoded": "body:form-urlencoded",
    "multipartform": "body:multipart-form",
    "graphql": "body:graphql",
    "graphqlvars": "body:graphql:vars",
    "sparql": "body:sparql",
}

_SCRIPT_HOOKS = {
    "script:pre-request": "pre_request",
    "script:post-response": "post_response",
    "tests": "test",
}

_AUTH_BLOCK_PREFIX = "auth:"


# ---------------------------------------------------------------------------
# .bru block parser
# ---------------------------------------------------------------------------


def parse_bru_blocks(text: str) -> dict[str, str]:
    """Parse top-level ``name { ... }`` and ``name [ ... ]`` blocks.

    Brace depth is tracked outside strings/comments so nested JSON and
    JavaScript bodies are preserved.  Duplicate block names are concatenated.
    """

    blocks: dict[str, str] = {}
    pattern = re.compile(r"(?m)^[ \t]*([A-Za-z][A-Za-z0-9_:-]*)[ \t]*([\{\[])[ \t]*")
    pos = 0
    while True:
        match = pattern.search(text, pos)
        if match is None:
            break
        name = match.group(1)
        opener = match.group(2)
        closer = "}" if opener == "{" else "]"
        start = match.end()
        end = _find_block_end(text, start, opener, closer)
        if end is None:
            raise ImportFailedError(f"Unclosed Bruno block {name!r}")
        content = text[start:end]
        if name in blocks:
            blocks[name] = blocks[name] + "\n" + content
        else:
            blocks[name] = content
        pos = end + 1
    return blocks


def _find_block_end(text: str, start: int, opener: str, closer: str) -> int | None:
    depth = 1
    index = start
    length = len(text)
    quote: str | None = None
    track_comments = opener == "{"
    while index < length:
        char = text[index]
        if quote is not None:
            if char == "\\" and index + 1 < length:
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if track_comments and char == "/" and index + 1 < length:
            nxt = text[index + 1]
            if nxt == "/":
                newline = text.find("\n", index + 2)
                if newline == -1:
                    return None
                index = newline + 1
                continue
            if nxt == "*":
                end_comment = text.find("*/", index + 2)
                if end_comment == -1:
                    return None
                index = end_comment + 2
                continue
        if track_comments and char in ("'", '"', "`"):
            quote = char
            index += 1
            continue
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _dedent(content: str) -> str:
    return textwrap.dedent(content).strip("\n")


@dataclass(frozen=True)
class _Pair:
    key: str
    value: str
    enabled: bool


def _parse_pairs(content: str) -> list[_Pair]:
    pairs: list[_Pair] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        enabled = True
        if line.startswith("~"):
            enabled = False
            line = line[1:].lstrip()
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if not key:
            continue
        pairs.append(_Pair(key, value.strip(), enabled))
    return pairs


def _pairs_map(content: str, *, include_disabled: bool = False) -> dict[str, str]:
    result: dict[str, str] = {}
    for pair in _parse_pairs(content):
        if pair.enabled or include_disabled:
            result[pair.key] = pair.value
    return result


def _parse_list(value: str | None) -> list[str]:
    if not value:
        return []
    text = value.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if not text.strip():
        return []
    pieces = text.split(",") if "," in text else re.split(r"\s+", text)
    items: list[str] = []
    for piece in pieces:
        cleaned = piece.strip().strip("\"'").strip()
        if cleaned:
            items.append(cleaned)
    return items


def _add_multi(mapping: dict[str, Any], key: str, value: str) -> None:
    if key in mapping:
        existing = mapping[key]
        if isinstance(existing, list):
            existing.append(value)
        else:
            mapping[key] = [existing, value]
    else:
        mapping[key] = value


# ---------------------------------------------------------------------------
# Assertion conversion (shared with the OpenCollection importer)
# ---------------------------------------------------------------------------


def _unquote(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        if text[0] == '"':
            try:
                parsed = json.loads(text)
                if isinstance(parsed, str):
                    return parsed
            except json.JSONDecodeError:
                pass
        return text[1:-1]
    return text


def _assertion_value(argument: str) -> Any:
    text = argument.strip()
    if not text:
        return ""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return _unquote(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def convert_assertion(lhs: str, operator: str, argument: str) -> dict[str, Any] | str:
    """Return an assertion dict or an error message."""

    def value_of() -> Any:
        return _assertion_value(argument)

    def text_of() -> str:
        return _unquote(argument)

    def match_op(allow_numeric: bool = True) -> tuple[str, Any] | str:
        if operator in ("eq", "equal", "equals"):
            return "equals", value_of()
        if operator in ("neq", "noteq", "notequal", "notequals", "not_equal"):
            return "not_equals", value_of()
        if operator in ("contains",):
            return "contains", value_of()
        if operator in ("matches",):
            return "matches", text_of()
        if operator in ("startswith", "starts_with"):
            return "matches", "^" + re.escape(text_of())
        if operator in ("endswith", "ends_with"):
            return "matches", re.escape(text_of()) + "$"
        if operator in ("isdefined", "is_defined"):
            return "exists", True
        if operator in ("isundefined", "is_undefined"):
            return "exists", False
        if operator in ("isnull", "is_null"):
            return "equals", None
        if operator in ("isnotnull", "is_not_null"):
            return "not_equals", None
        if operator in ("isnumber", "is_number"):
            return "type", "number"
        if operator in ("isstring", "is_string"):
            return "type", "string"
        if operator in ("isboolean", "is_boolean"):
            return "type", "boolean"
        if operator in ("isarray", "is_array"):
            return "type", "array"
        if operator in ("isobject", "is_object"):
            return "type", "object"
        if operator == "in":
            parsed = value_of()
            return ("in", parsed if isinstance(parsed, list) else [parsed])
        if allow_numeric and operator in ("gt", "gte", "lt", "lte"):
            parsed = value_of()
            if isinstance(parsed, bool) or not isinstance(parsed, (int, float)):
                return f"operator {operator!r} requires a numeric argument"
            return operator, parsed
        return f"operator {operator!r} is not supported"

    if lhs == "res.status":
        parsed = value_of()
        if operator not in ("eq", "equal", "equals"):
            return f"status assertion only supports 'eq' (got {operator!r})"
        if isinstance(parsed, bool) or not isinstance(parsed, int) or not (100 <= parsed <= 599):
            return "status value must be an HTTP status integer"
        return {"status": parsed}

    if lhs.startswith("res.headers.") or lhs.startswith("res.headers["):
        name = lhs[len("res.headers"):]
        if name.startswith("."):
            name = name[1:]
        elif name.startswith("["):
            name = _unquote(name[1:-1]) if name.endswith("]") else name
        name = name.strip()
        if not name:
            return "missing header name"
        mapped = match_op(allow_numeric=False)
        if isinstance(mapped, str):
            return mapped
        key, expected = mapped
        return {"header": {"name": name, key: expected}}

    if lhs == "res.body" or lhs.startswith("res.body.") or lhs.startswith("res.body["):
        path = lhs[len("res.body"):]
        if path.startswith("."):
            path = path[1:]
        if not path:
            path = "$"
        mapped = match_op()
        if isinstance(mapped, str):
            return mapped
        key, expected = mapped
        return {"json": {"path": path, key: expected}}

    if lhs in ("res.responseTime", "res.response_time"):
        parsed = value_of()
        if isinstance(parsed, bool) or not isinstance(parsed, (int, float)):
            return "response time assertion requires a numeric millisecond value"
        if operator in ("lt", "lte"):
            if parsed <= 0:
                return "less_than bound must be positive"
            return {"response_time": {"less_than": parsed}}
        if operator in ("gt", "gte"):
            if parsed < 0:
                return "greater_than bound must be non-negative"
            return {"response_time": {"greater_than": parsed}}
        return f"operator {operator!r} is not supported for response time"
    return f"unsupported assertion target {lhs!r}"


# ---------------------------------------------------------------------------
# Import state
# ---------------------------------------------------------------------------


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


class BrunoImporter(BaseImporter):
    source_format = "bruno"

    def import_project(self, source: str | Path, *, project_name: str | None = None) -> ImportResult:
        root = Path(source).resolve()
        if not root.is_dir():
            raise ImportFailedError(f"Bruno source is not a directory: {source}")
        from lyra.importers.opencollection import (
            OpenCollectionImporter,
            find_opencollection_config,
        )

        if find_opencollection_config(root) is not None:
            return OpenCollectionImporter().import_project(
                root, project_name=project_name
            )
        config_path = root / "bruno.json"
        if not config_path.is_file():
            raise ImportFailedError(
                f"Not a Bruno collection: {config_path} was not found "
                "(open an OpenCollection with opencollection.yml/.yaml)"
            )
        try:
            bruno_config = json.loads(reject_unsupported_encoding(config_path))
        except json.JSONDecodeError as exc:
            raise ImportFailedError(f"Invalid bruno.json: {exc}") from exc
        if not isinstance(bruno_config, dict):
            raise ImportFailedError("bruno.json must contain a JSON object")
        name = project_name or str(bruno_config.get("name") or root.name)
        ignore = {str(item) for item in bruno_config.get("ignore", []) if item}
        report = MigrationReport(self.source_format, name)
        report.add(
            MigrationStatus.CONVERTED,
            "project",
            "bruno.json",
            f"Bruno collection '{name}' converted to native YAML project",
        )

        files: dict[str, str] = {}
        used_ids: set[str] = set()
        pending: list[_PendingRequest] = []
        folder_display: dict[str, str] = {}
        environment_names: list[str] = []
        default_env: str | None = None

        self._walk(
            root=root,
            directory=root,
            rel_dir=Path("."),
            settings=_Settings(),
            is_root=True,
            ignore=ignore,
            used_ids=used_ids,
            pending=pending,
            folder_display=folder_display,
            report=report,
        )

        # Environments
        env_dir = root / "environments"
        if env_dir.is_dir() and not env_dir.is_symlink():
            used_env_slugs: set[str] = set()
            for env_path in sorted(env_dir.glob("*.bru")):
                if env_path.is_symlink():
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "environment",
                        env_path.relative_to(root).as_posix(),
                        "Symbolic link was not followed and was skipped",
                    )
                    continue
                env_data, _env_name = self._parse_environment(env_path, root, report)
                if env_data is None:
                    continue
                slug = unique_slug(slugify(env_path.stem, fallback="environment"), used_env_slugs)
                # Keep the YAML name equal to the CLI-facing slug.
                env_data["name"] = slug
                add_yaml_file(files, f"environments/{slug}.yaml", env_data)
                environment_names.append(slug)
                report.add(
                    MigrationStatus.CONVERTED,
                    "environment",
                    f"environments/{env_path.name}",
                    f"Environment converted to environments/{slug}.yaml",
                )
            if environment_names:
                default_env = "development" if "development" in environment_names else environment_names[0]

        # Resolve dependencies.
        lookup: dict[str, str] = {}
        ambiguous: set[str] = set()
        for item in pending:
            keys = {
                item.task_id.lower(),
                item.rel_path.lower(),
                item.rel_path[:-4].lower() if item.rel_path.lower().endswith(".bru") else item.rel_path.lower(),
            }
            no_suffix = item.rel_path[:-4] if item.rel_path.endswith(".bru") else item.rel_path
            keys.add(no_suffix.replace("/", "-").lower())
            keys.add(slugify(no_suffix))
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

        # Group requests into collections.
        collections: dict[str, dict[str, Any]] = {}
        for item in sorted(pending, key=lambda r: (r.collection_key, r.seq, r.rel_path)):
            if item.collection_key not in collections:
                collections[item.collection_key] = {
                    "name": folder_display.get(item.collection_key, "Root" if item.collection_key == "root" else item.collection_key),
                    "requests": [],
                }
            collections[item.collection_key]["requests"].append(item.entry)

        collection_refs: list[dict[str, str]] = []
        used_collection_slugs: set[str] = set()
        for key, collection in collections.items():
            base_slug = "root" if key == "root" else slugify(key.split("/")[-1], fallback="collection")
            slug = unique_slug(base_slug, used_collection_slugs)
            doc = {
                "version": "1",
                "name": collection["name"],
                "requests": collection["requests"],
            }
            add_yaml_file(files, f"collections/{slug}.yaml", doc)
            collection_refs.append({"name": collection["name"], "file": f"collections/{slug}.yaml"})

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
        if default_env is not None:
            project_doc["environments"] = {"default": default_env}
        add_yaml_file(files, "project.yaml", project_doc)

        result = ImportResult(project_name=name, files=files, migration=report)
        result.finalize()
        return result

    # -- directory walk ---------------------------------------------------

    def _walk(
        self,
        *,
        root: Path,
        directory: Path,
        rel_dir: Path,
        settings: _Settings,
        is_root: bool,
        ignore: set[str],
        used_ids: set[str],
        pending: list[_PendingRequest],
        folder_display: dict[str, str],
        report: MigrationReport,
    ) -> None:
        current = settings
        settings_file = directory / ("collection.bru" if is_root else "folder.bru")
        if settings_file.is_file():
            blocks = parse_bru_blocks(reject_unsupported_encoding(settings_file))
            source_rel = settings_file.relative_to(root).as_posix()
            prefix = "collection" if is_root else f"folder-{slugify(rel_dir.as_posix(), fallback='folder')}"
            meta = _pairs_map(blocks.get("meta", ""))
            if is_root and rel_dir == Path("."):
                folder_display.setdefault("root", "Root")
            if not is_root and meta.get("name"):
                folder_display[rel_dir.parts[0]] = meta["name"] if len(rel_dir.parts) == 1 else folder_display.get(rel_dir.parts[0], rel_dir.parts[0])
            current = self._apply_settings(settings, blocks, source=source_rel, prefix=prefix, report=report)

        entries = sorted(directory.iterdir(), key=lambda p: p.name)
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if is_root and entry.name in ("environments", "bruno.json", "collection.bru"):
                continue
            if entry.name in ignore:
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
                self._walk(
                    root=root,
                    directory=entry,
                    rel_dir=(rel_dir / entry.name) if rel_dir != Path(".") else Path(entry.name),
                    settings=current,
                    is_root=False,
                    ignore=ignore,
                    used_ids=used_ids,
                    pending=pending,
                    folder_display=folder_display,
                    report=report,
                )
            elif entry.is_file() and entry.suffix == ".bru" and entry.name != "folder.bru":
                rel_path = entry.relative_to(root).as_posix()
                base = slugify(rel_path[:-4], fallback="request")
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
                    folder_display.setdefault(collection_key, rel_dir.parts[0])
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

    # -- settings ---------------------------------------------------------

    def _apply_settings(
        self,
        base: _Settings,
        blocks: dict[str, str],
        *,
        source: str,
        prefix: str,
        report: MigrationReport,
    ) -> _Settings:
        settings = replace(base, headers=dict(base.headers), variables=dict(base.variables))
        handled: set[str] = {"meta", "docs", "headers", "vars:pre-request"}
        for pair in _parse_pairs(blocks.get("headers", "")):
            if pair.enabled:
                # Case-insensitive override of inherited headers.
                for existing in list(settings.headers):
                    if existing.lower() == pair.key.lower():
                        del settings.headers[existing]
                settings.headers[pair.key] = pair.value
            else:
                report.add(
                    MigrationStatus.PARTIAL,
                    "headers",
                    source,
                    f"Disabled header {pair.key!r} was skipped",
                )
        for pair in _parse_pairs(blocks.get("vars:pre-request", "")):
            if pair.enabled:
                settings.variables[pair.key] = pair.value
            else:
                report.add(
                    MigrationStatus.PARTIAL,
                    "variables",
                    source,
                    f"Disabled variable {pair.key!r} was skipped",
                )
        handled.update(self._extract_script_blocks(blocks, prefix=prefix, source=source, report=report))
        if any(name.lower().startswith(_AUTH_BLOCK_PREFIX) for name in blocks) or "auth" in blocks:
            auth, defined = self._parse_auth(blocks, None, source=source, report=report, request_id=None)
            if defined:
                settings.auth = auth
                settings.auth_defined = True
            handled.update(name for name in blocks if name.lower().startswith(_AUTH_BLOCK_PREFIX) or name == "auth")
        for block_name in blocks:
            if block_name not in handled:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "block",
                    source,
                    f"Bruno settings block {block_name!r} has no native equivalent and was not converted",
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
        text = reject_unsupported_encoding(entry)
        blocks = parse_bru_blocks(text)
        meta = _pairs_map(blocks.get("meta", ""))
        name = meta.get("name") or entry.stem
        try:
            seq = int(meta.get("seq", "1000000"))
        except ValueError:
            seq = 1000000
        tags = [tag.lower() for tag in _parse_list(meta.get("tags"))]
        raw_dependencies = _parse_list(meta.get("dependsOn") or meta.get("depends_on"))
        if "depends_on" in blocks:
            for raw_line in blocks["depends_on"].splitlines():
                cleaned = raw_line.strip().lstrip("-").strip().strip("\"'")
                if cleaned:
                    raw_dependencies.append(cleaned)

        method_block = next(
            (key for key in blocks if key.lower() in _METHOD_BLOCKS), None
        )
        if method_block is None:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                rel_path,
                "File does not contain a recognised HTTP method block (get/post/...) and was not imported",
                request_id=task_id,
            )
            return None
        method_pairs = _pairs_map(blocks[method_block])
        url = method_pairs.get("url", "").strip()
        if not url:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                rel_path,
                "Request has no URL and was not imported",
                request_id=task_id,
            )
            return None
        method = _METHOD_BLOCKS[method_block.lower()]
        handled: set[str] = {
            "meta", "docs", "headers", "params:query", "assert",
            "vars:pre-request", "vars:post-response", method_block,
        }

        # Headers and query parameters.
        headers = dict(settings.headers)
        for pair in _parse_pairs(blocks.get("headers", "")):
            if pair.enabled:
                for existing in list(headers):
                    if existing.lower() == pair.key.lower():
                        del headers[existing]
                headers[pair.key] = pair.value
            else:
                report.add(
                    MigrationStatus.PARTIAL,
                    "headers",
                    rel_path,
                    f"Disabled header {pair.key!r} was skipped",
                    request_id=task_id,
                )
        params: dict[str, Any] = {}
        for pair in _parse_pairs(blocks.get("params:query", "")):
            if pair.enabled:
                _add_multi(params, pair.key, pair.value)
            else:
                report.add(
                    MigrationStatus.PARTIAL,
                    "params",
                    rel_path,
                    f"Disabled query parameter {pair.key!r} was skipped",
                    request_id=task_id,
                )
        handled.add("headers")
        handled.add("params:query")

        # Request variables (inherited + own).
        variables: dict[str, Any] = dict(settings.variables)
        for pair in _parse_pairs(blocks.get("vars:pre-request", "")):
            if pair.enabled:
                variables[pair.key] = pair.value
            else:
                report.add(
                    MigrationStatus.PARTIAL,
                    "variables",
                    rel_path,
                    f"Disabled variable {pair.key!r} was skipped",
                    request_id=task_id,
                )
        handled.add("vars:pre-request")

        # Body.
        body_mode = method_pairs.get("body")
        body, body_blocks_used = self._parse_body(
            blocks, body_mode, rel_path=rel_path, task_id=task_id, prefix=task_id, report=report
        )
        handled.update(body_blocks_used)

        # Auth.
        handled.update(name for name in blocks if name.lower().startswith(_AUTH_BLOCK_PREFIX) or name == "auth")
        auth, auth_defined = self._parse_auth(
            blocks,
            method_pairs.get("auth"),
            source=rel_path,
            report=report,
            request_id=task_id,
        )
        if not auth_defined and settings.auth_defined:
            auth = settings.auth

        # Assertions.
        assertions: list[dict[str, Any]] = []
        if "assert" in blocks:
            assertions = self._parse_assertions(
                blocks["assert"], rel_path=rel_path, request_id=task_id, report=report
            )
        handled.add("assert")

        # Scripts and post-response variables -> migration artifacts.
        handled.update(
            self._extract_script_blocks(blocks, prefix=task_id, source=rel_path, report=report, request_id=task_id)
        )
        if "vars:post-response" in blocks:
            raw_vars = _dedent(blocks["vars:post-response"]).strip()
            if raw_vars:
                artifact = f"migration/scripts/{task_id}.post_response_vars.txt"
                report.add_artifact(
                    artifact,
                    raw_vars + "\n",
                    source=rel_path,
                    category="variables",
                    message=(
                        "Bruno post-response variables block was extracted but not translated; "
                        "recreate the logic in post_response(ctx) or extract/."
                    ),
                    status=MigrationStatus.MANUAL,
                    request_id=task_id,
                )
            handled.add("vars:post-response")

        description: str | None = None
        if "docs" in blocks:
            docs = _dedent(blocks["docs"]).strip()
            if docs:
                description = docs
            handled.add("docs")

        handled.add("meta")
        for block_name in blocks:
            if block_name not in handled:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "block",
                    rel_path,
                    f"Bruno block {block_name!r} has no native equivalent and was not converted",
                    request_id=task_id,
                )

        request_spec: dict[str, Any] = {"method": method, "url": url}
        if params:
            request_spec["params"] = params
        if headers:
            request_spec["headers"] = headers
        if body is not None:
            request_spec["body"] = body
        if auth is not None:
            request_spec["auth"] = auth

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

    def _parse_body(
        self,
        blocks: dict[str, str],
        mode_hint: str | None,
        *,
        rel_path: str,
        task_id: str,
        prefix: str,
        report: MigrationReport,
    ) -> tuple[dict[str, Any] | None, set[str]]:
        used: set[str] = set()
        body_blocks = {
            name: content
            for name, content in blocks.items()
            if name.lower().startswith("body:")
        }
        if not body_blocks and mode_hint is None:
            return None, used
        mode = (mode_hint or "").strip().lower().replace("-", "").replace("_", "")
        if not mode:
            for candidate in ("json", "text", "xml", "formurlencoded", "multipartform", "graphql", "sparql"):
                if _BODY_BLOCK_BY_MODE[candidate] in blocks:
                    mode = candidate
                    break
        if mode in ("", "none"):
            for extra in body_blocks:
                report.add(
                    MigrationStatus.PARTIAL,
                    "body",
                    rel_path,
                    f"Body block {extra!r} was ignored because body mode is 'none'",
                    request_id=task_id,
                )
                used.add(extra)
            return None, used

        def raw_of(name: str) -> tuple[str, str]:
            block_name = _BODY_BLOCK_BY_MODE.get(name, _BODY_BLOCK_BY_MODE.get(mode, ""))
            content = blocks.get(block_name, "")
            used.add(block_name)
            return _dedent(content), block_name

        if mode == "json":
            used.add("body:json")
            raw = _dedent(blocks.get("body:json", "")).strip()
            if not raw:
                return None, used
            try:
                return {"json": json.loads(raw)}, used
            except json.JSONDecodeError as exc:
                report.add(
                    MigrationStatus.PARTIAL,
                    "body",
                    rel_path,
                    f"JSON body could not be parsed ({exc.msg}); preserved as raw text",
                    request_id=task_id,
                )
                return {"raw": raw + "\n", "content_type": "application/json"}, used
        if mode in ("text", "xml"):
            content, block_name = raw_of(mode)
            used.add(block_name)
            if not content:
                return None, used
            content_type = "text/plain" if mode == "text" else "application/xml"
            return {"raw": content, "content_type": content_type}, used
        if mode == "formurlencoded":
            block_name = "body:form-urlencoded"
            used.add(block_name)
            form: dict[str, Any] = {}
            for pair in _parse_pairs(blocks.get(block_name, "")):
                if pair.enabled:
                    _add_multi(form, pair.key, pair.value)
                else:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        rel_path,
                        f"Disabled form field {pair.key!r} was skipped",
                        request_id=task_id,
                    )
            return ({"form": form} if form else None), used
        if mode == "multipartform":
            block_name = "body:multipart-form"
            used.add(block_name)
            multipart: dict[str, Any] = {}
            file_pattern = re.compile(r"^@file\((.*)\)$")
            for pair in _parse_pairs(blocks.get(block_name, "")):
                if not pair.enabled:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        rel_path,
                        f"Disabled multipart field {pair.key!r} was skipped",
                        request_id=task_id,
                    )
                    continue
                file_match = file_pattern.match(pair.value.strip())
                value: Any
                if file_match:
                    file_path = file_match.group(1).strip().strip("\"'")
                    if not file_path:
                        report.add(
                            MigrationStatus.UNSUPPORTED,
                            "body",
                            rel_path,
                            f"Multipart field {pair.key!r} has an empty file reference and was skipped",
                            request_id=task_id,
                        )
                        continue
                    value = {"file": file_path}
                else:
                    value = pair.value
                _add_multi(multipart, pair.key, value)
            return ({"multipart": multipart} if multipart else None), used
        if mode == "graphql":
            used.add("body:graphql")
            used.add("body:graphql:vars")
            from textwrap import dedent

            query = dedent(blocks.get("body:graphql", "")).strip()
            raw_vars = dedent(blocks.get("body:graphql:vars", "")).strip()
            variables: Any = {}
            if raw_vars:
                try:
                    variables = json.loads(raw_vars)
                except json.JSONDecodeError as exc:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        rel_path,
                        f"GraphQL variables were not valid JSON ({exc.msg}); imported with empty variables",
                        request_id=task_id,
                    )
                    variables = {}
            if not query:
                return None, used
            return {"json": {"query": query, "variables": variables}}, used
        if mode == "sparql":
            used.update(name for name in body_blocks)
            raw = _dedent(blocks.get("body:sparql", "")).strip()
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
            return None, used

        used.update(body_blocks)
        report.add(
            MigrationStatus.UNSUPPORTED,
            "body",
            rel_path,
            f"Unsupported body mode {mode_hint!r} was not converted",
            request_id=task_id,
        )
        return None, used

    # -- auth -------------------------------------------------------------

    def _parse_auth(
        self,
        blocks: dict[str, str],
        mode_hint: str | None,
        *,
        source: str,
        report: MigrationReport,
        request_id: str | None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Return ``(auth_config_or_None, explicitly_defined)``."""

        def normalize(value: str) -> str:
            return re.sub(r"[^a-z0-9]", "", value.lower())

        auth_blocks: dict[str, str] = {}
        for name, content in blocks.items():
            if name.lower().startswith(_AUTH_BLOCK_PREFIX):
                auth_blocks[normalize(name[len(_AUTH_BLOCK_PREFIX):])] = content
        mode = mode_hint
        if mode is None and "auth" in blocks:
            mode = _pairs_map(blocks["auth"]).get("mode")
        if mode is None or not mode.strip():
            if not auth_blocks:
                return None, False
            normalized_mode = next(iter(auth_blocks))
        else:
            normalized_mode = normalize(mode)
            if normalized_mode == "":
                return None, False
            if normalized_mode == "inherit":
                return None, False
            if normalized_mode == "none":
                return None, True
        if normalized_mode == "none":
            return None, True
        supported = {"basic", "bearer", "apikey"}
        if normalized_mode not in supported:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "auth",
                source,
                f"Bruno auth type {mode or normalized_mode!r} is not supported natively; configure authentication manually",
                request_id=request_id,
            )
            return None, True
        if normalized_mode not in auth_blocks:
            report.add(
                MigrationStatus.PARTIAL,
                "auth",
                source,
                f"Auth mode {normalized_mode!r} has no matching auth block; authentication was omitted",
                request_id=request_id,
            )
            return None, True
        pairs = _pairs_map(auth_blocks[normalized_mode])
        if normalized_mode == "basic":
            return (
                {
                    "type": "basic",
                    "username": pairs.get("username", ""),
                    "password": pairs.get("password", ""),
                },
                True,
            )
        if normalized_mode == "bearer":
            token = pairs.get("token", "")
            if not token:
                report.add(
                    MigrationStatus.PARTIAL,
                    "auth",
                    source,
                    "Bearer auth block has no token; authentication was omitted",
                    request_id=request_id,
                )
                return None, True
            return {"type": "bearer", "token": token}, True
        # apikey
        key = pairs.get("key") or pairs.get("name") or ""
        value = pairs.get("value") or ""
        placement = (pairs.get("placement") or pairs.get("in") or "header").strip().lower()
        if placement in ("query", "queryparams", "query_params"):
            placement = "query"
        elif placement in ("header", "headers"):
            placement = "header"
        else:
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
                "API key auth block is missing key or value; authentication was omitted",
                request_id=request_id,
            )
            return None, True
        return {"type": "api_key", "key": key, "value": value, "in": placement}, True

    # -- assertions -------------------------------------------------------

    def _parse_assertions(
        self,
        content: str,
        *,
        rel_path: str,
        request_id: str,
        report: MigrationReport,
    ) -> list[dict[str, Any]]:
        assertions: list[dict[str, Any]] = []
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith("//"):
                continue
            if ":" not in line:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "assertion",
                    rel_path,
                    f"Assertion line {line!r} could not be parsed",
                    request_id=request_id,
                )
                continue
            lhs, rhs = line.split(":", 1)
            lhs = lhs.strip()
            rhs = rhs.strip()
            parts = rhs.split(None, 1)
            if not parts:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "assertion",
                    rel_path,
                    f"Assertion line {line!r} has no operator",
                    request_id=request_id,
                )
                continue
            operator = parts[0].lower()
            argument = parts[1].strip() if len(parts) > 1 else ""
            assertion = convert_assertion(lhs, operator, argument)
            if isinstance(assertion, str):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "assertion",
                    rel_path,
                    f"Assertion {line!r} was not converted: {assertion}",
                    request_id=request_id,
                )
                continue
            try:
                AssertionSpec.model_validate(assertion)
            except Exception as exc:  # pydantic ValidationError
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "assertion",
                    rel_path,
                    f"Assertion {line!r} could not be represented natively: {exc}",
                    request_id=request_id,
                )
                continue
            assertions.append(assertion)
        return assertions

    # -- scripts ----------------------------------------------------------

    def _extract_script_blocks(
        self,
        blocks: dict[str, str],
        *,
        prefix: str,
        source: str,
        report: MigrationReport,
        request_id: str | None = None,
    ) -> set[str]:
        handled: set[str] = set()
        for block_name, hook in _SCRIPT_HOOKS.items():
            if block_name not in blocks:
                continue
            handled.add(block_name)
            raw = _dedent(blocks[block_name]).strip("\n")
            if not raw.strip():
                continue
            artifact = f"migration/scripts/{prefix}.{hook}.js"
            report.add_artifact(
                artifact,
                raw + "\n",
                source=source,
                category="javascript",
                message=(
                    f"Bruno JavaScript block {block_name!r} was extracted for hook {hook!r}; "
                    "it was not executed or translated. Rewrite it in Python and wire it under scripts."
                ),
                status=MigrationStatus.MANUAL,
                request_id=request_id,
            )
        for block_name in blocks:
            if block_name.lower().startswith("script:") and block_name not in _SCRIPT_HOOKS:
                handled.add(block_name)
                hook = slugify(block_name.split(":", 1)[1], fallback="script").replace("-", "_")
                raw = _dedent(blocks[block_name]).strip("\n")
                if not raw.strip():
                    continue
                artifact = f"migration/scripts/{prefix}.{hook}.js"
                report.add_artifact(
                    artifact,
                    raw + "\n",
                    source=source,
                    category="javascript",
                    message=(
                        f"Bruno JavaScript block {block_name!r} has no direct lifecycle mapping; "
                        "extracted for manual migration"
                    ),
                    status=MigrationStatus.MANUAL,
                    request_id=request_id,
                )
        return handled

    # -- environments -----------------------------------------------------

    def _parse_environment(
        self, path: Path, root: Path, report: MigrationReport
    ) -> tuple[dict[str, Any] | None, str]:
        source_rel = path.relative_to(root).as_posix()
        blocks = parse_bru_blocks(reject_unsupported_encoding(path))
        variables: dict[str, Any] = {}
        secrets: dict[str, Any] = {}
        for pair in _parse_pairs(blocks.get("vars", "")):
            if pair.enabled:
                variables[pair.key] = pair.value
                if pair.value and is_sensitive_key(pair.key):
                    report.add(
                        MigrationStatus.MANUAL,
                        "secret",
                        source_rel,
                        f"Environment variable {pair.key!r} has a credential-like name but was "
                        f"not declared under 'vars:secret', so its value was copied into the "
                        f"generated YAML in plaintext. Move it to an environment secret or "
                        f"'lyra secrets' before committing the project.",
                    )
            else:
                report.add(
                    MigrationStatus.PARTIAL,
                    "variables",
                    source_rel,
                    f"Disabled environment variable {pair.key!r} was skipped",
                )
        secret_content = blocks.get("vars:secret", "")
        names: list[str] = []
        for raw_line in secret_content.splitlines():
            line = raw_line.strip().strip(",").strip()
            if not line or line.startswith("#") or line.startswith("//") or line in ("[", "]"):
                continue
            if line.startswith("[") and line.endswith("]"):
                line = line[1:-1].strip()
            if ":" in line:
                line = line.split(":", 1)[0].strip()
            line = line.strip("\"'")
            if line:
                names.append(line)
        for secret_name in names:
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*$", secret_name):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "secret",
                    source_rel,
                    f"Secret name {secret_name!r} is not a valid identifier and was not converted",
                )
                continue
            secrets[secret_name] = {"source": "environment", "key": secret_name}
            report.add(
                MigrationStatus.MANUAL,
                "secret",
                source_rel,
                f"Secret variable {secret_name!r} was declared but its value was not copied. "
                f"Set environment variable {secret_name!r} (or switch the secret source to "
                "'encrypted' after running 'lyra secrets init/set').",
            )
        data: dict[str, Any] = {"version": "1", "name": path.stem}
        if variables:
            data["variables"] = variables
        if secrets:
            data["secrets"] = secrets
        return data, path.stem


__all__ = ["BrunoImporter", "parse_bru_blocks"]
