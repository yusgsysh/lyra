"""Structured JSON report."""

from __future__ import annotations

import json

from apitest.core.result import RunResult
from apitest.reporting.base import Reporter, build_report_dict
from apitest.utils.redaction import Redactor


class JsonReporter(Reporter):
    format_name = "json"

    def render(self, result: RunResult, redactor: Redactor) -> str:
        """Serialize the complete redacted execution result."""

        data = build_report_dict(result, redactor)
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
