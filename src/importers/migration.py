"""Migration report models shared by all importers.

Nothing imported from an external format is silently discarded: every converted,
partial, unsupported or manual item is recorded here and rendered to
``migration/migration.json`` and ``migration/MIGRATION.md``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any


class MigrationStatus(StrEnum):
    CONVERTED = "converted"          # fully converted (完全转换)
    PARTIAL = "partial"              # partially converted (部分转换)
    UNSUPPORTED = "unsupported"      # no native equivalent (不支持)
    MANUAL = "manual"                # requires manual rewrite (需要手工迁移)


@dataclass(frozen=True)
class MigrationItem:
    status: MigrationStatus
    category: str
    source: str
    message: str
    request_id: str | None = None
    artifact: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "status": self.status.value,
            "category": self.category,
            "source": self.source,
            "message": self.message,
        }
        if self.request_id:
            data["request_id"] = self.request_id
        if self.artifact:
            data["artifact"] = self.artifact
        return data


@dataclass
class MigrationReport:
    source_format: str
    source_name: str
    items: list[MigrationItem] = field(default_factory=list)
    artifacts: dict[str, str] = field(default_factory=dict)

    def add(
        self,
        status: MigrationStatus,
        category: str,
        source: str,
        message: str,
        *,
        request_id: str | None = None,
        artifact: str | None = None,
    ) -> None:
        self.items.append(
            MigrationItem(
                status=status,
                category=category,
                source=source,
                message=message,
                request_id=request_id,
                artifact=artifact,
            )
        )

    def add_artifact(
        self,
        relative_path: str,
        content: str,
        *,
        source: str,
        category: str,
        message: str,
        status: MigrationStatus = MigrationStatus.MANUAL,
        request_id: str | None = None,
    ) -> str:
        """Register an extracted original artifact (e.g. a JavaScript file)."""

        self.artifacts[relative_path] = content
        self.add(
            status,
            category,
            source,
            message,
            request_id=request_id,
            artifact=relative_path,
        )
        return relative_path

    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in MigrationStatus}
        for item in self.items:
            counts[item.status.value] += 1
        counts["total"] = len(self.items)
        return counts

    @property
    def requires_attention(self) -> bool:
        return any(
            item.status in (MigrationStatus.PARTIAL, MigrationStatus.UNSUPPORTED, MigrationStatus.MANUAL)
            for item in self.items
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1",
            "source": {"format": self.source_format, "name": self.source_name},
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "summary": self.counts(),
            "items": [item.to_dict() for item in self.items],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    def to_markdown(self, project_name: str) -> str:
        counts = self.counts()
        lines = [
            f"# Migration report: {self.source_name}",
            "",
            f"Generated project: **{project_name}**  ",
            f"Source format: **{self.source_format}**",
            "",
            "## Summary",
            "",
            "| Status | Count |",
            "| --- | ---: |",
            f"| converted (完全转换) | {counts['converted']} |",
            f"| partial (部分转换) | {counts['partial']} |",
            f"| unsupported (不支持) | {counts['unsupported']} |",
            f"| manual (需要手工迁移) | {counts['manual']} |",
            f"| **total** | **{counts['total']}** |",
            "",
        ]
        if self.requires_attention:
            lines.extend(
                [
                    "> **Action required:** some configuration was not fully converted.",
                    "> Nothing was silently dropped: review every `partial`, `unsupported` and",
                    "> `manual` item below before relying on the imported project.",
                    "",
                ]
            )
        else:
            lines.extend(["All configuration was converted without manual follow-up.", ""])

        lines.append("## JavaScript policy")
        lines.append("")
        lines.append(
            "JavaScript is **never executed or automatically translated** to Python. "
            "Original scripts are extracted into `migration/scripts/` and listed as "
            "`manual` items; rewrite the required logic as Python hooks "
            "(`pre_request(ctx)`, `post_response(ctx)`, `test(ctx)`) and reference them "
            "from the request's `scripts:` section."
        )
        lines.append("")
        lines.append("## Items")
        lines.append("")
        lines.append("| # | Status | Category | Request | Source | Message | Artifact |")
        lines.append("| ---: | --- | --- | --- | --- | --- | --- |")
        for index, item in enumerate(self.items, start=1):
            cells = [
                str(index),
                item.status.value,
                item.category,
                item.request_id or "",
                item.source,
                item.message,
                item.artifact or "",
            ]
            escaped = [str(cell).replace("|", "\\|").replace("\n", " ") for cell in cells]
            lines.append("| " + " | ".join(escaped) + " |")
        lines.append("")
        if self.artifacts:
            lines.append("## Extracted artifacts")
            lines.append("")
            for path in sorted(self.artifacts):
                lines.append(f"- `{path}`")
            lines.append("")
        return "\n".join(lines)


@dataclass
class ImportResult:
    project_name: str
    files: dict[str, str]
    migration: MigrationReport

    def finalize(self) -> None:
        """Attach extracted artifacts and both migration report formats."""

        for relative_path, content in self.migration.artifacts.items():
            self.files.setdefault(relative_path, content)
        self.files["migration/migration.json"] = self.migration.to_json()
        self.files["migration/MIGRATION.md"] = self.migration.to_markdown(self.project_name)
