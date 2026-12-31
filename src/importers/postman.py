"""Postman Collection v2.1 (and environment) importer.

JavaScript pre-request/test scripts are extracted verbatim into
``migration/scripts`` and listed as ``manual`` - they are never executed or
translated.  The importer is independent of the execution engine and only
produces native YAML files plus a migration report.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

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

_ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_HOOKS = {
    "prerequest": "pre_request",
    "pre-request": "pre_request",
    "pre_request": "pre_request",
    "test": "test",
    "tests": "test",
    "postresponse": "post_response",
    "post-response": "post_response",
    "post_response": "post_response",
}


def _add_multi(mapping: dict[str, Any], key: str, value: Any) -> None:
    if key in mapping:
        existing = mapping[key]
        if isinstance(existing, list):
            existing.append(value)
        else:
            mapping[key] = [existing, value]
    else:
        mapping[key] = value


def _description(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, Mapping):
        content = value.get("content")
        if isinstance(content, str):
            return content.strip() or None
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


class PostmanImporter(BaseImporter):
    source_format = "postman"

    def import_project(
        self,
        collection_path: str | Path,
        *,
        project_name: str | None = None,
        environment_paths: Sequence[str | Path] = (),
    ) -> ImportResult:
        path = Path(collection_path).resolve()
        if not path.is_file():
            raise ImportFailedError(f"Postman collection file not found: {collection_path}")
        try:
            data = json.loads(reject_unsupported_encoding(path))
        except json.JSONDecodeError as exc:
            raise ImportFailedError(f"Invalid Postman collection JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ImportFailedError("Postman collection file must contain a JSON object")
        info = data.get("info")
        items = data.get("item")
        if not isinstance(info, Mapping) or not isinstance(items, list):
            raise ImportFailedError(
                "Not a Postman Collection v2.1 file: missing 'info' object or 'item' array"
            )
        schema = str(info.get("schema", ""))
        if schema and "v2.1" not in schema:
            raise ImportFailedError(
                f"Only Postman Collection v2.1 is supported; found schema {schema!r}"
            )
        original_name = str(info.get("name") or path.stem)
        name = project_name or original_name
        report = MigrationReport(self.source_format, name)
        file_label = path.name
        report.add(
            MigrationStatus.CONVERTED,
            "collection",
            file_label,
            f"Postman collection {original_name!r} converted to native YAML project",
        )
        if not schema:
            report.add(
                MigrationStatus.PARTIAL,
                "collection",
                file_label,
                "Collection schema was not declared; assuming Postman Collection v2.1",
            )

        # Collection variables -> project-level variables.
        collection_variables: dict[str, Any] = {}
        raw_variables = data.get("variable", [])
        if isinstance(raw_variables, list):
            for variable in raw_variables:
                if not isinstance(variable, Mapping):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "variable",
                        file_label,
                        "Malformed collection variable entry was skipped",
                    )
                    continue
                key = variable.get("key")
                if not isinstance(key, str) or not key:
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "variable",
                        file_label,
                        "Collection variable without a key was skipped",
                    )
                    continue
                if variable.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "variable",
                        file_label,
                        f"Disabled collection variable {key!r} was skipped",
                    )
                    continue
                if str(variable.get("type", "")).lower() == "secret":
                    report.add(
                        MigrationStatus.MANUAL,
                        "secret",
                        file_label,
                        f"Secret collection variable {key!r} was not copied. Provide it through an "
                        "environment secret, --secret, or change the request to use ctx.env.get_secret().",
                    )
                    continue
                value = variable.get("value")
                collection_variables[key] = "" if value is None else value
        elif raw_variables not in (None, []):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "variable",
                file_label,
                "Collection 'variable' field is not an array and was skipped",
            )

        # Collection-level scripts and auth.
        self._extract_events(
            data.get("event"), prefix="collection", source=file_label, report=report, request_id=None
        )
        inherited_auth: dict[str, Any] | None = None
        collection_auth = data.get("auth")
        if collection_auth is not None:
            converted, _defined = self._convert_auth(
                collection_auth, source=file_label, report=report, request_id=None
            )
            inherited_auth = converted

        used_ids: set[str] = set()
        pending: list[dict[str, Any]] = []
        self._walk_items(
            items=items,
            folder_path=[],
            inherited_auth=inherited_auth,
            file_label=file_label,
            report=report,
            used_ids=used_ids,
            pending=pending,
            source_hint="item",
        )

        # Build request files and collections.
        files: dict[str, str] = {}
        groups: dict[str, dict[str, Any]] = {}
        for item in pending:
            add_yaml_file(files, f"requests/{item['id']}.yaml", item["document"])
            group_key = item["group_key"]
            if group_key not in groups:
                groups[group_key] = {"name": item["group_name"], "requests": []}
            groups[group_key]["requests"].append(
                {"id": item["id"], "file": f"requests/{item['id']}.yaml"}
            )
            report.add(
                MigrationStatus.CONVERTED,
                "request",
                item["source"],
                f"Request converted to requests/{item['id']}.yaml",
                request_id=item["id"],
            )
        collection_refs: list[dict[str, str]] = []
        used_collection_slugs: set[str] = set()
        for key, group in groups.items():
            base_slug = "root" if key == "root" else slugify(key, fallback="collection")
            slug = unique_slug(base_slug, used_collection_slugs)
            add_yaml_file(
                files,
                f"collections/{slug}.yaml",
                {"version": "1", "name": group["name"], "requests": group["requests"]},
            )
            collection_refs.append({"name": group["name"], "file": f"collections/{slug}.yaml"})

        # Environments.
        environment_names: list[str] = []
        used_env_slugs: set[str] = set()
        for env_path in environment_paths:
            slug, env_doc, env_label = self._import_environment(env_path, report, used_env_slugs)
            add_yaml_file(files, f"environments/{slug}.yaml", env_doc)
            environment_names.append(slug)
            report.add(
                MigrationStatus.CONVERTED,
                "environment",
                env_label,
                f"Environment converted to environments/{slug}.yaml",
            )

        project_doc: dict[str, Any] = {"version": "1", "name": name}
        description = _description(info.get("description"))
        if description:
            project_doc["description"] = description
        project_doc["settings"] = {"timeout": 30, "retry": {"attempts": 1, "delay": 0}}
        if collection_variables:
            project_doc["variables"] = collection_variables
        if environment_names:
            default_env = "development" if "development" in environment_names else environment_names[0]
            project_doc["environments"] = {"default": default_env}
        project_doc["collections"] = collection_refs
        add_yaml_file(files, "project.yaml", project_doc)

        result = ImportResult(project_name=name, files=files, migration=report)
        result.finalize()
        return result

    # -- traversal --------------------------------------------------------

    def _walk_items(
        self,
        *,
        items: list[Any],
        folder_path: list[str],
        inherited_auth: dict[str, Any] | None,
        file_label: str,
        report: MigrationReport,
        used_ids: set[str],
        pending: list[dict[str, Any]],
        source_hint: str,
    ) -> None:
        for index, item in enumerate(items):
            if not isinstance(item, Mapping):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "item",
                    f"{file_label}#{source_hint}[{index}]",
                    "Non-object item in Postman collection was skipped",
                )
                continue
            item_name = str(item.get("name") or "Item")
            path_label = "/".join([*folder_path, item_name])
            if "item" in item:
                sub_items = item.get("item")
                if not isinstance(sub_items, list):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "folder",
                        f"{file_label}#{path_label}",
                        "Folder has a non-array 'item' field and was skipped",
                    )
                    continue
                folder_prefix = "folder-" + slugify("/".join([*folder_path, item_name]), fallback="folder")
                folder_source = f"{file_label}#{path_label}"
                self._extract_events(
                    item.get("event"),
                    prefix=folder_prefix,
                    source=folder_source,
                    report=report,
                    request_id=None,
                )
                folder_auth = inherited_auth
                if item.get("auth") is not None:
                    converted, defined = self._convert_auth(
                        item.get("auth"), source=folder_source, report=report, request_id=None
                    )
                    if defined:
                        folder_auth = converted
                self._walk_items(
                    items=sub_items,
                    folder_path=[*folder_path, item_name],
                    inherited_auth=folder_auth,
                    file_label=file_label,
                    report=report,
                    used_ids=used_ids,
                    pending=pending,
                    source_hint=path_label,
                )
                continue
            if "request" not in item:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "item",
                    f"{file_label}#{path_label}",
                    "Item has neither 'request' nor 'item' and was skipped",
                )
                continue
            source_label = f"{file_label}#{path_label}"
            converted = self._parse_request_item(
                item=item,
                item_name=item_name,
                folder_path=folder_path,
                inherited_auth=inherited_auth,
                source=source_label,
                file_label=file_label,
                report=report,
                used_ids=used_ids,
            )
            if converted is not None:
                pending.append(converted)

    # -- request parsing --------------------------------------------------

    def _parse_request_item(
        self,
        *,
        item: Mapping[str, Any],
        item_name: str,
        folder_path: list[str],
        inherited_auth: dict[str, Any] | None,
        source: str,
        file_label: str,
        report: MigrationReport,
        used_ids: set[str],
    ) -> dict[str, Any] | None:
        raw_request = item.get("request")
        if isinstance(raw_request, str):
            request: dict[str, Any] = {"method": "GET", "url": raw_request}
        elif isinstance(raw_request, Mapping):
            request = dict(raw_request)
        else:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                source,
                "Request object is malformed and was skipped",
            )
            return None

        # Identifier from the full folder path + request name.
        id_parts = [*folder_path, item_name]
        raw_id = slugify("-".join(id_parts), fallback="request")
        if raw_id[0].isdigit():
            raw_id = "req-" + raw_id
        request_id = raw_id
        if request_id in used_ids:
            suffix = 2
            while f"{raw_id}-{suffix}" in used_ids:
                suffix += 1
            request_id = f"{raw_id}-{suffix}"
        used_ids.add(request_id)

        method = str(request.get("method") or "GET").strip().upper()
        if method not in _ALLOWED_METHODS:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                source,
                f"HTTP method {method!r} is not supported and the request was skipped",
                request_id=request_id,
            )
            return None

        url, params = self._parse_url(
            request.get("url"),
            source=source,
            request_id=request_id,
            report=report,
        )
        if not url:
            report.add(
                MigrationStatus.UNSUPPORTED,
                "request",
                source,
                "Request has no usable URL and was skipped",
                request_id=request_id,
            )
            return None

        headers: dict[str, str] = {}
        raw_headers = request.get("header", [])
        if isinstance(raw_headers, list):
            for entry in raw_headers:
                if not isinstance(entry, Mapping):
                    report.add(
                        MigrationStatus.PARTIAL,
                        "headers",
                        source,
                        "Malformed header entry was skipped",
                        request_id=request_id,
                    )
                    continue
                key = entry.get("key")
                if not isinstance(key, str) or not key:
                    continue
                if entry.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "headers",
                        source,
                        f"Disabled header {key!r} was skipped",
                        request_id=request_id,
                    )
                    continue
                value = _as_text(entry.get("value"))
                if key.lower() in {existing.lower() for existing in headers}:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "headers",
                        source,
                        f"Duplicate header {key!r}; the last value was kept",
                        request_id=request_id,
                    )
                    for existing in [name for name in headers if name.lower() == key.lower()]:
                        del headers[existing]
                headers[key] = value
        elif raw_headers not in (None, []):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "headers",
                source,
                "Request 'header' field is not an array and was skipped",
                request_id=request_id,
            )

        body = self._parse_body(
            request.get("body"),
            headers,
            source=source,
            request_id=request_id,
            report=report,
        )

        # Authentication inheritance/override.
        auth: dict[str, Any] | None = inherited_auth
        if "auth" in request and request.get("auth") is not None:
            converted_auth, defined = self._convert_auth(
                request.get("auth"), source=source, report=report, request_id=request_id
            )
            if defined:
                auth = converted_auth

        # Events (scripts) are extracted only, never attached as executable code.
        self._extract_events(
            item.get("event"),
            prefix=request_id,
            source=source,
            report=report,
            request_id=request_id,
        )
        if item.get("response"):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "examples",
                source,
                f"{len(item.get('response') or [])} saved Postman response example(s) were not converted",
                request_id=request_id,
            )
        if item.get("protocolProfileBehavior"):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "behavior",
                source,
                "Postman protocolProfileBehavior options were not converted",
                request_id=request_id,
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
            "id": request_id,
            "name": item_name,
        }
        description = _description(item.get("description")) or _description(request.get("description"))
        if description:
            document["description"] = description
        document["request"] = request_spec

        if folder_path:
            group_key = folder_path[0]
            group_name = folder_path[0]
        else:
            group_key = "root"
            group_name = "Root"
        return {
            "id": request_id,
            "source": source,
            "document": document,
            "group_key": group_key,
            "group_name": group_name,
        }

    # -- URL --------------------------------------------------------------

    def _parse_url(
        self,
        raw_url: Any,
        *,
        source: str,
        request_id: str,
        report: MigrationReport,
    ) -> tuple[str, dict[str, Any]]:
        params: dict[str, Any] = {}
        query_entries: list[Any] | None = None
        path_variables: list[Any] = []
        if isinstance(raw_url, str):
            url = raw_url.strip()
        elif isinstance(raw_url, Mapping):
            raw = raw_url.get("raw")
            if isinstance(raw, str) and raw.strip():
                url = raw.strip()
            else:
                protocol = str(raw_url.get("protocol") or "http")
                host = raw_url.get("host", [])
                host_text = ".".join(str(part) for part in host) if isinstance(host, list) else str(host)
                path = raw_url.get("path", [])
                if isinstance(path, list):
                    path_text = "/".join(str(part) for part in path)
                else:
                    path_text = str(path)
                port = raw_url.get("port")
                netloc = host_text + (f":{port}" if port not in (None, "") else "")
                url = f"{protocol}://{netloc}/{path_text.lstrip('/')}" if netloc else path_text
            raw_query = raw_url.get("query")
            if isinstance(raw_query, list):
                query_entries = raw_query
            raw_vars = raw_url.get("variable")
            if isinstance(raw_vars, list):
                path_variables = raw_vars
        else:
            return "", {}

        # Substitute Postman :path variables when values are available.
        for variable in path_variables:
            if not isinstance(variable, Mapping):
                continue
            key = variable.get("key")
            if not isinstance(key, str) or not key:
                continue
            if variable.get("disabled") is True:
                report.add(
                    MigrationStatus.PARTIAL,
                    "url",
                    source,
                    f"Disabled URL path variable {key!r} was skipped",
                    request_id=request_id,
                )
                continue
            value = variable.get("value")
            if value in (None, ""):
                continue
            pattern = r"(?<![A-Za-z0-9_]):" + re.escape(key) + r"(?![A-Za-z0-9_])"
            replacement = _as_text(value)
            url = re.sub(pattern, lambda _m, r=replacement: r, url)

        # If Postman supplies a structured query list, move it into params.
        if query_entries is not None:
            parts = urlsplit(url)
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", parts.fragment))
            if not query_entries and parts.query:
                # An empty structured list must not silently discard a query in raw.
                for raw_key, raw_value in parse_qsl(parts.query, keep_blank_values=True):
                    _add_multi(params, raw_key, raw_value)
                query_entries = []
            for entry in query_entries:
                if not isinstance(entry, Mapping):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "params",
                        source,
                        "Malformed query parameter entry was skipped",
                        request_id=request_id,
                    )
                    continue
                key = entry.get("key")
                if not isinstance(key, str) or not key:
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "params",
                        source,
                        "Query parameter without a key was skipped",
                        request_id=request_id,
                    )
                    continue
                if entry.get("disabled") is True:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "params",
                        source,
                        f"Disabled query parameter {key!r} was skipped",
                        request_id=request_id,
                    )
                    continue
                value = entry.get("value")
                _add_multi(params, key, "" if value is None else _as_text(value))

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
                source,
                "Path variable(s) converted to {{variable}} placeholders: "
                + ", ".join(f":{name}" for name in dict.fromkeys(unresolved))
                + ". Define these variables in the environment or request.",
                request_id=request_id,
            )
        return url, params

    # -- body -------------------------------------------------------------

    def _parse_body(
        self,
        body: Any,
        headers: dict[str, str],
        *,
        source: str,
        request_id: str,
        report: MigrationReport,
    ) -> dict[str, Any] | None:
        if body is None:
            return None
        if not isinstance(body, Mapping):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "body",
                source,
                "Request body is not an object and was skipped",
                request_id=request_id,
            )
            return None
        if body.get("disabled") is True:
            report.add(
                MigrationStatus.PARTIAL,
                "body",
                source,
                "Disabled request body was skipped",
                request_id=request_id,
            )
            return None
        mode = str(body.get("mode") or "").lower()
        header_ct = next(
            (value for key, value in headers.items() if key.lower() == "content-type"), None
        )

        if mode == "raw":
            raw = _as_text(body.get("raw"))
            if raw == "":
                return None
            options = body.get("options")
            language = ""
            if isinstance(options, Mapping):
                raw_opts = options.get("raw")
                if isinstance(raw_opts, Mapping):
                    language = str(raw_opts.get("language") or "").lower()
            if language == "json" or (not language and header_ct and "json" in header_ct.lower()):
                try:
                    return {"json": json.loads(raw)}
                except json.JSONDecodeError as exc:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        source,
                        f"Raw JSON body could not be parsed ({exc.msg}); preserved as raw text",
                        request_id=request_id,
                    )
                    return {"raw": raw, "content_type": header_ct or "application/json"}
            content_types = {
                "xml": "application/xml",
                "html": "text/html",
                "text": "text/plain",
                "javascript": "application/javascript",
            }
            if language in content_types:
                return {"raw": raw, "content_type": header_ct or content_types[language]}
            if language:
                report.add(
                    MigrationStatus.PARTIAL,
                    "body",
                    source,
                    f"Unknown raw body language {language!r}; preserved as text",
                    request_id=request_id,
                )
            return {"raw": raw, "content_type": header_ct or "text/plain"}

        if mode == "urlencoded":
            entries = body.get("urlencoded", [])
            form: dict[str, Any] = {}
            if isinstance(entries, list):
                for entry in entries:
                    if not isinstance(entry, Mapping):
                        report.add(
                            MigrationStatus.PARTIAL,
                            "body",
                            source,
                            "Malformed urlencoded field was skipped",
                            request_id=request_id,
                        )
                        continue
                    key = entry.get("key")
                    if not isinstance(key, str) or not key:
                        continue
                    if entry.get("disabled") is True:
                        report.add(
                            MigrationStatus.PARTIAL,
                            "body",
                            source,
                            f"Disabled form field {key!r} was skipped",
                            request_id=request_id,
                        )
                        continue
                    _add_multi(form, key, _as_text(entry.get("value")))
            return {"form": form} if form else None

        if mode == "formdata":
            entries = body.get("formdata", [])
            multipart: dict[str, Any] = {}
            if isinstance(entries, list):
                for entry in entries:
                    if not isinstance(entry, Mapping):
                        report.add(
                            MigrationStatus.PARTIAL,
                            "body",
                            source,
                            "Malformed formdata field was skipped",
                            request_id=request_id,
                        )
                        continue
                    key = entry.get("key")
                    if not isinstance(key, str) or not key:
                        continue
                    if entry.get("disabled") is True:
                        report.add(
                            MigrationStatus.PARTIAL,
                            "body",
                            source,
                            f"Disabled multipart field {key!r} was skipped",
                            request_id=request_id,
                        )
                        continue
                    if str(entry.get("type", "text")).lower() == "file":
                        src = entry.get("src")
                        sources = src if isinstance(src, list) else [src]
                        for file_src in sources:
                            if not isinstance(file_src, str) or not file_src:
                                report.add(
                                    MigrationStatus.UNSUPPORTED,
                                    "body",
                                    source,
                                    f"File field {key!r} has no source path and was skipped",
                                    request_id=request_id,
                                )
                                continue
                            file_value: dict[str, Any] = {"file": file_src}
                            if entry.get("contentType"):
                                file_value["content_type"] = _as_text(entry.get("contentType"))
                            if isinstance(entry.get("filename"), str) and entry.get("filename"):
                                file_value["filename"] = entry["filename"]
                            _add_multi(multipart, key, file_value)
                    else:
                        _add_multi(multipart, key, _as_text(entry.get("value")))
            return {"multipart": multipart} if multipart else None

        if mode == "file":
            file_block = body.get("file")
            src = file_block.get("src") if isinstance(file_block, Mapping) else None
            if not isinstance(src, str) or not src:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "body",
                    source,
                    "Binary file body has no src path and was skipped",
                    request_id=request_id,
                )
                return None
            result: dict[str, Any] = {"file": src}
            if header_ct:
                result["content_type"] = header_ct
            return result

        if mode == "graphql":
            graphql = body.get("graphql")
            if not isinstance(graphql, Mapping):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "body",
                    source,
                    "GraphQL body is malformed and was skipped",
                    request_id=request_id,
                )
                return None
            query = graphql.get("query")
            if not isinstance(query, str) or not query.strip():
                return None
            variables_value = graphql.get("variables")
            variables: Any = {}
            if isinstance(variables_value, str) and variables_value.strip():
                try:
                    variables = json.loads(variables_value)
                except json.JSONDecodeError as exc:
                    report.add(
                        MigrationStatus.PARTIAL,
                        "body",
                        source,
                        f"GraphQL variables were not valid JSON ({exc.msg}); imported as empty object",
                        request_id=request_id,
                    )
                    variables = {}
            elif isinstance(variables_value, Mapping):
                variables = dict(variables_value)
            return {"json": {"query": query, "variables": variables}}

        if mode in ("", "none"):
            return None

        report.add(
            MigrationStatus.UNSUPPORTED,
            "body",
            source,
            f"Postman body mode {mode!r} is not supported and was skipped",
            request_id=request_id,
        )
        return None

    # -- auth -------------------------------------------------------------

    @staticmethod
    def _auth_params(value: Any) -> dict[str, str]:
        result: dict[str, str] = {}
        if isinstance(value, Mapping):
            for key, item in value.items():
                result[str(key)] = _as_text(item)
        elif isinstance(value, list):
            for entry in value:
                if isinstance(entry, Mapping) and entry.get("key") is not None:
                    result[str(entry.get("key"))] = _as_text(entry.get("value"))
        return result

    def _convert_auth(
        self,
        auth: Any,
        *,
        source: str,
        report: MigrationReport,
        request_id: str | None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Return ``(config_or_None, explicitly_defined)``."""

        if not isinstance(auth, Mapping):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "auth",
                source,
                "Malformed Postman auth object was ignored",
                request_id=request_id,
            )
            return None, True
        auth_type = str(auth.get("type") or "").strip().lower()
        if not auth_type:
            return None, False
        if auth_type == "noauth":
            return None, True
        if auth_type == "bearer":
            token = self._auth_params(auth.get("bearer")).get("token", "")
            if not token:
                report.add(
                    MigrationStatus.PARTIAL,
                    "auth",
                    source,
                    "Bearer auth has no token value; authentication was omitted",
                    request_id=request_id,
                )
                return None, True
            return {"type": "bearer", "token": token}, True
        if auth_type == "basic":
            params = self._auth_params(auth.get("basic"))
            return (
                {
                    "type": "basic",
                    "username": params.get("username", ""),
                    "password": params.get("password", ""),
                },
                True,
            )
        if auth_type == "apikey":
            params = self._auth_params(auth.get("apikey"))
            key = params.get("key", "")
            value = params.get("value", "")
            placement = params.get("in", "header").strip().lower()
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
            f"Postman auth type {auth_type!r} is not supported natively; configure authentication manually",
            request_id=request_id,
        )
        return None, True

    # -- scripts ----------------------------------------------------------

    def _extract_events(
        self,
        events: Any,
        *,
        prefix: str,
        source: str,
        report: MigrationReport,
        request_id: str | None,
    ) -> None:
        if events is None:
            return
        if not isinstance(events, list):
            report.add(
                MigrationStatus.UNSUPPORTED,
                "javascript",
                source,
                "Postman 'event' field is not an array and was skipped",
                request_id=request_id,
            )
            return
        counts: dict[str, int] = {}
        for index, event in enumerate(events):
            if not isinstance(event, Mapping):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "javascript",
                    source,
                    f"Malformed event[{index}] was skipped",
                    request_id=request_id,
                )
                continue
            listen = str(event.get("listen") or "").strip().lower()
            hook = _HOOKS.get(listen)
            if hook is None:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "javascript",
                    source,
                    f"Postman event listen type {listen!r} is not supported and was skipped",
                    request_id=request_id,
                )
                continue
            script = event.get("script")
            content = ""
            if isinstance(script, Mapping):
                exec_value = script.get("exec", [])
                if isinstance(exec_value, list):
                    content = "\n".join(str(line) for line in exec_value)
                elif isinstance(exec_value, str):
                    content = exec_value
            elif isinstance(script, str):
                content = script
            content = content.rstrip("\n")
            if not content.strip():
                continue
            counts[hook] = counts.get(hook, 0) + 1
            suffix = "" if counts[hook] == 1 else f"-{counts[hook]}"
            artifact = f"migration/scripts/{prefix}.{hook}{suffix}.js"
            report.add_artifact(
                artifact,
                content + "\n",
                source=f"{source} (event[{index}], listen={listen})",
                category="javascript",
                message=(
                    f"Postman JavaScript event was extracted for hook {hook!r}; it was not "
                    "executed or translated. Rewrite it in Python and wire it under scripts."
                ),
                status=MigrationStatus.MANUAL,
                request_id=request_id,
            )

    # -- environments -----------------------------------------------------

    def _import_environment(
        self,
        environment_path: str | Path,
        report: MigrationReport,
        used_slugs: set[str],
    ) -> tuple[str, dict[str, Any], str]:
        path = Path(environment_path).resolve()
        if not path.is_file():
            raise ImportFailedError(f"Postman environment file not found: {environment_path}")
        try:
            data = json.loads(reject_unsupported_encoding(path))
        except json.JSONDecodeError as exc:
            raise ImportFailedError(f"Invalid Postman environment JSON in {path.name}: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("values"), list):
            raise ImportFailedError(
                f"{path.name} is not a Postman environment file (missing 'values' array)"
            )
        name = str(data.get("name") or path.stem)
        slug = unique_slug(slugify(name, fallback="environment"), used_slugs)
        label = path.name
        variables: dict[str, Any] = {}
        secrets: dict[str, Any] = {}
        for index, entry in enumerate(data["values"]):
            if not isinstance(entry, Mapping):
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "variable",
                    label,
                    f"Malformed environment value at index {index} was skipped",
                )
                continue
            key = entry.get("key")
            if not isinstance(key, str) or not key:
                report.add(
                    MigrationStatus.UNSUPPORTED,
                    "variable",
                    label,
                    f"Environment value at index {index} has no key and was skipped",
                )
                continue
            if entry.get("enabled") is False:
                report.add(
                    MigrationStatus.PARTIAL,
                    "variable",
                    label,
                    f"Disabled environment variable {key!r} was skipped",
                )
                continue
            if str(entry.get("type", "")).lower() == "secret":
                if not re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*$", key):
                    report.add(
                        MigrationStatus.UNSUPPORTED,
                        "secret",
                        label,
                        f"Secret variable name {key!r} is not a valid identifier and was skipped",
                    )
                    continue
                secrets[key] = {"source": "environment", "key": key}
                report.add(
                    MigrationStatus.MANUAL,
                    "secret",
                    label,
                    f"Secret environment variable {key!r} was declared but its value was not copied. "
                    f"Set environment variable {key!r} (or switch the source to 'encrypted' after "
                    "'lyra secrets init/set').",
                )
                continue
            value = entry.get("value")
            variables[key] = "" if value is None else value
            if value and is_sensitive_key(key):
                # The value will be written into the generated YAML in
                # plaintext because Postman did not mark it as type=secret.
                # Runtime output is masked (credential-like name), but the
                # at-rest copy in a committed file is a leak risk: flag it.
                report.add(
                    MigrationStatus.MANUAL,
                    "secret",
                    label,
                    f"Environment variable {key!r} has a credential-like name but was not "
                    f"typed as 'secret' in Postman, so its value was copied into the "
                    f"generated YAML in plaintext. Move it to an environment secret or "
                    f"'lyra secrets' before committing the project.",
                )
        document: dict[str, Any] = {"version": "1", "name": slug}
        if variables:
            document["variables"] = variables
        if secrets:
            document["secrets"] = secrets
        return slug, document, label


__all__ = ["PostmanImporter"]
