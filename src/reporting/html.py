"""Self-contained HTML report using Outlook-safe table layouts and inline styles."""

from __future__ import annotations

import html
import json
import re
from typing import Any

from lyra.core.result import RunResult
from lyra.reporting.base import Reporter, build_report_dict
from lyra.utils.redaction import Redactor

_INVALID_HTML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FONT = "Arial, Helvetica, sans-serif"
_MONO = "Consolas, 'Courier New', monospace"

_STATUS_COLORS: dict[str, tuple[str, str]] = {
    "PASSED": ("#166534", "#dcfce7"),
    "FAILED": ("#991b1b", "#fee2e2"),
    "SKIPPED": ("#92400e", "#fef3c7"),
    "CANCELLED": ("#6b21a8", "#f3e8ff"),
    "PENDING": ("#374151", "#e5e7eb"),
    "RUNNING": ("#1d4ed8", "#dbeafe"),
}


def _clean(value: object) -> str:
    return _INVALID_HTML_RE.sub("", str(value))


def _esc(value: object) -> str:
    return html.escape(_clean(value), quote=True)


def _text(value: object, fallback: str = "") -> str:
    if value is None:
        return _esc(fallback)
    return _esc(value)


def _value_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return str(value)


def _esc_multiline(value: object) -> str:
    cleaned = _clean(value).replace("\r\n", "\n").replace("\r", "\n")
    return "<br />".join(html.escape(line, quote=True) for line in cleaned.split("\n"))


def _duration(ms: float) -> str:
    if ms >= 1000:
        return f"{ms / 1000.0:.2f} s"
    return f"{ms:.1f} ms"


def _table_open(extra_style: str = "") -> str:
    style = f"border-collapse:collapse;{extra_style}" if extra_style else "border-collapse:collapse;"
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'border="0" style="{style}">'
    )


class HtmlReporter(Reporter):
    """Render a redacted report that displays in browsers and Microsoft Outlook."""

    format_name = "html"

    def render(self, result: RunResult, redactor: Redactor) -> str:
        data = build_report_dict(result, redactor)
        passed = bool(data["summary"].get("success"))
        status_label = "PASSED" if passed else "FAILED"
        accent_fg, accent_bg = _STATUS_COLORS[status_label]

        rows: list[str] = [
            self._header(data, status_label, accent_fg, accent_bg),
            self._meta_and_summary(data),
            self._notices(data),
            self._tasks(data),
            self._failures(data),
            self._skipped(data),
            self._footer(data),
        ]
        title = _esc(f"lyra report - {data['project']} - {status_label}")
        return self._page(title, "\n".join(row for row in rows if row))

    def _page(self, title: str, inner: str) -> str:
        return (
            '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
            '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" lang="en">\n'
            "<head>\n"
            '<meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
            f"<title>{title}</title>\n"
            "<!--[if mso]>\n"
            '<style type="text/css">\n'
            "table, td { font-family: Arial, Helvetica, sans-serif; }\n"
            "</style>\n"
            "<![endif]-->\n"
            "</head>\n"
            '<body bgcolor="#f1f5f9" style="margin:0;padding:0;background-color:#f1f5f9;">\n'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            'bgcolor="#f1f5f9" style="border-collapse:collapse;background-color:#f1f5f9;">\n'
            "<tr>\n"
            '<td align="center" style="padding:24px 12px;">\n'
            '<table role="presentation" width="720" cellpadding="0" cellspacing="0" border="0" '
            'bgcolor="#ffffff" align="center" '
            'style="width:720px;max-width:100%;border-collapse:collapse;background-color:#ffffff;'
            'border:1px solid #d1d5db;">\n'
            f"{inner}\n"
            "</table>\n"
            "</td>\n"
            "</tr>\n"
            "</table>\n"
            "</body>\n"
            "</html>\n"
        )

    def _header(
        self,
        data: dict[str, Any],
        status_label: str,
        accent_fg: str,
        accent_bg: str,
    ) -> str:
        return (
            "<tr>\n"
            '<td bgcolor="#111827" style="padding:20px 24px;background-color:#111827;'
            f'font-family:{_FONT};">\n'
            + _table_open()
            + "\n<tr>\n"
            '<td valign="middle" style="font-size:20px;font-weight:bold;color:#ffffff;'
            'line-height:24px;">lyra test report</td>\n'
            '<td align="right" valign="middle">\n'
            '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
            'align="right" style="border-collapse:collapse;">\n'
            "<tr>\n"
            f'<td bgcolor="{accent_bg}" style="padding:4px 10px;background-color:{accent_bg};'
            f"color:{accent_fg};font-family:{_FONT};font-size:12px;font-weight:bold;"
            f'line-height:16px;">{_esc(status_label)}</td>\n'
            "</tr>\n</table>\n"
            "</td>\n</tr>\n</table>\n"
            "</td>\n</tr>\n"
        )

    def _meta_and_summary(self, data: dict[str, Any]) -> str:
        summary = data["summary"]
        project = _text(data.get("project"), "-")
        environment = _text(data.get("environment"), "-")
        mode = _text(data.get("mode"), "full")
        workers = _text(data.get("workers"), "-")
        started = _text(data.get("started_at"), "-")
        duration = _duration(float(data.get("duration_ms") or 0.0))

        stats = [
            ("Total", summary.get("total", 0), "#111827", "#f8fafc", "#e5e7eb"),
            ("Passed", summary.get("passed", 0), "#166534", "#f0fdf4", "#bbf7d0"),
            ("Failed", summary.get("failed", 0), "#991b1b", "#fef2f2", "#fecaca"),
            ("Skipped", summary.get("skipped", 0), "#92400e", "#fffbeb", "#fde68a"),
            ("Cancelled", summary.get("cancelled", 0), "#6b21a8", "#faf5ff", "#e9d5ff"),
            ("Duration", duration, "#1f2937", "#f8fafc", "#e5e7eb"),
        ]
        stat_cells = []
        for label, value, fg, bg, border in stats:
            stat_cells.append(
                f'<td width="16%" align="center" valign="top" bgcolor="{bg}" '
                f'style="padding:10px 4px;background-color:{bg};border:1px solid {border};'
                f"font-family:{_FONT};\">"
                f'<span style="font-size:11px;font-weight:bold;color:#6b7280;'
                f'text-transform:uppercase;">{_esc(label)}</span><br />'
                f'<span style="font-size:18px;font-weight:bold;color:{fg};'
                f'line-height:22px;">{_esc(value)}</span></td>\n'
            )

        return (
            "<tr>\n"
            f'<td style="padding:20px 24px 12px 24px;font-family:{_FONT};">\n'
            + _table_open()
            + "\n"
            '<tr>\n'
            f'<td width="50%" valign="top" style="padding:0 12px 10px 0;font-size:13px;'
            f'color:#374151;line-height:18px;font-family:{_FONT};">'
            '<strong style="color:#111827;">Project:</strong><br />'
            f"{project}</td>\n"
            f'<td width="50%" valign="top" style="padding:0 0 10px 0;font-size:13px;'
            f'color:#374151;line-height:18px;font-family:{_FONT};">'
            '<strong style="color:#111827;">Environment:</strong><br />'
            f"{environment}</td>\n"
            "</tr>\n<tr>\n"
            f'<td width="50%" valign="top" style="padding:0 12px 10px 0;font-size:13px;'
            f'color:#374151;line-height:18px;font-family:{_FONT};">'
            f'<strong style="color:#111827;">Mode:</strong> {mode}</td>\n'
            f'<td width="50%" valign="top" style="padding:0 0 10px 0;font-size:13px;'
            f'color:#374151;line-height:18px;font-family:{_FONT};">'
            f'<strong style="color:#111827;">Workers:</strong> {workers}</td>\n'
            "</tr>\n<tr>\n"
            f'<td width="50%" valign="top" style="padding:0 12px 0 0;font-size:13px;'
            f'color:#374151;line-height:18px;font-family:{_FONT};">'
            f'<strong style="color:#111827;">Started:</strong> {started}</td>\n'
            f'<td width="50%" valign="top" style="padding:0;font-size:13px;'
            f'color:#374151;line-height:18px;font-family:{_FONT};">'
            f'<strong style="color:#111827;">Duration:</strong> {_esc(duration)}</td>\n'
            "</tr>\n</table>\n"
            "</td>\n</tr>\n"
            "<tr>\n"
            f'<td style="padding:0 24px 20px 24px;font-family:{_FONT};">\n'
            + _table_open()
            + "\n<tr>\n"
            + "".join(stat_cells)
            + "</tr>\n</table>\n"
            "</td>\n</tr>\n"
        )

    def _notices(self, data: dict[str, Any]) -> str:
        messages: list[str] = []
        if data.get("timed_out"):
            messages.append("Run timeout was exceeded; pending tasks were cancelled.")
        if data.get("fail_fast_triggered"):
            messages.append("Fail-fast stopped pending tasks after the first failure.")
        if not messages:
            return ""
        content = "<br />".join(_esc(message) for message in messages)
        return (
            "<tr>\n"
            f'<td style="padding:0 24px 16px 24px;font-family:{_FONT};">\n'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            'bgcolor="#fffbeb" style="border-collapse:collapse;background-color:#fffbeb;">\n'
            "<tr>\n"
            '<td bgcolor="#fffbeb" style="padding:10px 12px;background-color:#fffbeb;'
            f"border-left:4px solid #d97706;color:#92400e;font-family:{_FONT};"
            f'font-size:13px;line-height:18px;">{content}</td>\n'
            "</tr>\n</table>\n"
            "</td>\n</tr>\n"
        )

    def _tasks(self, data: dict[str, Any]) -> str:
        rows: list[str] = []
        for index, task in enumerate(data.get("tasks") or []):
            status = str(task.get("status") or "")
            fg, bg = _STATUS_COLORS.get(status, ("#374151", "#f3f4f6"))
            request_cell = (
                f'<span style="font-size:13px;font-weight:bold;color:#111827;">'
                f'{_text(task.get("id"))}</span><br />'
                f'<span style="font-size:13px;color:#374151;">{_text(task.get("name"))}</span>'
            )
            tags = ", ".join(str(tag) for tag in (task.get("tags") or []))
            if tags:
                request_cell += (
                    f'<br /><span style="font-size:11px;color:#6b7280;">tags: {_esc(tags)}</span>'
                )
            if task.get("file"):
                request_cell += (
                    f'<br /><span style="font-size:11px;color:#6b7280;">'
                    f'{_text(task["file"])}</span>'
                )

            endpoint_cell = (
                f'<span style="font-size:12px;font-weight:bold;color:#111827;">'
                f'{_text(task.get("method"))}</span><br />'
                f'<span style="font-size:12px;color:#374151;word-break:break-all;'
                f'word-wrap:break-word;">{_text(task.get("url"))}</span>'
            )
            response_status = task.get("response_status")
            http_cell = _esc(response_status) if response_status is not None else "-"
            time_cell = _esc(_duration(float(task.get("duration_ms") or 0.0)))
            attempts = task.get("attempts")
            if attempts is not None:
                suffix = "" if attempts == 1 else "s"
                time_cell += (
                    f'<br /><span style="font-size:11px;color:#6b7280;">'
                    f"{_esc(attempts)} attempt{suffix}</span>"
                )
            if task.get("request_duration_ms") is not None:
                time_cell += (
                    f'<br /><span style="font-size:11px;color:#6b7280;">'
                    f"HTTP {_esc(_duration(float(task['request_duration_ms'])))}</span>"
                )
            row_bg = "#ffffff" if index % 2 == 0 else "#f9fafb"
            rows.append(
                f'<tr bgcolor="{row_bg}">\n'
                f'<td width="12%" align="center" valign="top" bgcolor="{bg}" '
                f'style="padding:8px 4px;background-color:{bg};border:1px solid #e5e7eb;'
                f"font-family:{_FONT};font-size:11px;font-weight:bold;color:{fg};\">"
                f"{_esc(status)}</td>\n"
                f'<td width="31%" valign="top" bgcolor="{row_bg}" '
                f'style="padding:8px 10px;background-color:{row_bg};border:1px solid #e5e7eb;'
                f'font-family:{_FONT};">{request_cell}</td>\n'
                f'<td width="34%" valign="top" bgcolor="{row_bg}" '
                f'style="padding:8px 10px;background-color:{row_bg};border:1px solid #e5e7eb;'
                f'font-family:{_FONT};">{endpoint_cell}</td>\n'
                f'<td width="9%" align="center" valign="top" bgcolor="{row_bg}" '
                f'style="padding:8px 6px;background-color:{row_bg};border:1px solid #e5e7eb;'
                f"font-family:{_FONT};font-size:12px;color:#111827;\">{http_cell}</td>\n"
                f'<td width="14%" align="center" valign="top" bgcolor="{row_bg}" '
                f'style="padding:8px 6px;background-color:{row_bg};border:1px solid #e5e7eb;'
                f'font-family:{_FONT};font-size:12px;color:#111827;">{time_cell}</td>\n'
                "</tr>\n"
            )
        if not rows:
            rows.append(
                '<tr><td colspan="5" align="center" style="padding:16px;'
                f"font-family:{_FONT};font-size:13px;color:#6b7280;\">No requests ran.</td></tr>\n"
            )

        return (
            "<tr>\n"
            f'<td style="padding:0 24px 8px 24px;font-family:{_FONT};font-size:16px;'
            'font-weight:bold;color:#111827;">Requests</td>\n'
            "</tr>\n"
            "<tr>\n"
            f'<td style="padding:0 24px 20px 24px;font-family:{_FONT};">\n'
            + _table_open()
            + "\n<tr>\n"
            '<th align="center" bgcolor="#f1f5f9" style="padding:8px 4px;background-color:#f1f5f9;'
            f"border:1px solid #d1d5db;font-family:{_FONT};font-size:12px;color:#374151;\">Status</th>\n"
            '<th align="left" bgcolor="#f1f5f9" style="padding:8px 10px;background-color:#f1f5f9;'
            f"border:1px solid #d1d5db;font-family:{_FONT};font-size:12px;color:#374151;\">Request</th>\n"
            '<th align="left" bgcolor="#f1f5f9" style="padding:8px 10px;background-color:#f1f5f9;'
            f"border:1px solid #d1d5db;font-family:{_FONT};font-size:12px;color:#374151;\">Endpoint</th>\n"
            '<th align="center" bgcolor="#f1f5f9" style="padding:8px 6px;background-color:#f1f5f9;'
            f"border:1px solid #d1d5db;font-family:{_FONT};font-size:12px;color:#374151;\">HTTP</th>\n"
            '<th align="center" bgcolor="#f1f5f9" style="padding:8px 6px;background-color:#f1f5f9;'
            f"border:1px solid #d1d5db;font-family:{_FONT};font-size:12px;color:#374151;\">Time</th>\n"
            "</tr>\n"
            + "".join(rows)
            + "</table>\n"
            "</td>\n</tr>\n"
        )

    def _failures(self, data: dict[str, Any]) -> str:
        failed = [task for task in (data.get("tasks") or []) if task.get("status") == "FAILED"]
        if not failed:
            return ""

        cards: list[str] = []
        for task in failed:
            blocks: list[str] = []
            errors = task.get("errors") or []
            for error in errors:
                meta = [f"[{error.get('category', 'error')}] {error.get('type', 'Error')}"]
                if error.get("phase"):
                    meta.append(f"phase: {error['phase']}")
                if error.get("code"):
                    meta.append(f"code: {error['code']}")
                if error.get("attempts") is not None:
                    meta.append(f"attempts: {error['attempts']}")
                blocks.append(
                    f'<tr><td style="padding:8px 0 0 0;font-size:13px;font-weight:bold;'
                    f'color:#991b1b;font-family:{_FONT};">{_esc("; ".join(meta))}</td></tr>\n'
                )
                blocks.append(
                    f'<tr><td style="padding:2px 0 0 0;font-size:13px;color:#374151;'
                    f'word-break:break-word;font-family:{_FONT};">'
                    f'{_text(error.get("message"))}</td></tr>\n'
                )
                traceback_text = error.get("traceback")
                if traceback_text:
                    blocks.append(
                        '<tr><td bgcolor="#f8fafc" style="padding:8px;'
                        'background-color:#f8fafc;border:1px solid #e5e7eb;'
                        f"font-family:{_MONO};font-size:11px;color:#374151;"
                        f'word-break:break-all;">{_esc_multiline(traceback_text)}</td></tr>\n'
                    )

            for assertion in task.get("assertions") or []:
                if assertion.get("passed"):
                    continue
                label = str(assertion.get("kind") or "")
                target = str(assertion.get("target") or "")
                heading = f"Assertion failed: {label} {target}".strip()
                blocks.append(
                    f'<tr><td style="padding:8px 0 0 0;font-size:13px;font-weight:bold;'
                    f'color:#991b1b;font-family:{_FONT};">{_esc(heading)}</td></tr>\n'
                )
                blocks.append(
                    f'<tr><td style="padding:2px 0 0 0;font-size:13px;color:#374151;'
                    f'font-family:{_FONT};">{_text(assertion.get("message"))}</td></tr>\n'
                )
                if assertion.get("expected") is not None:
                    blocks.append(
                        f'<tr><td style="padding:2px 0 0 0;font-size:12px;color:#374151;'
                        f'font-family:{_FONT};"><strong>Expected:</strong> '
                        f'<span style="font-family:{_MONO};word-break:break-all;">'
                        f'{_esc(_value_text(assertion["expected"]))}</span></td></tr>\n'
                    )
                if assertion.get("actual") is not None:
                    blocks.append(
                        f'<tr><td style="padding:2px 0 0 0;font-size:12px;color:#374151;'
                        f'font-family:{_FONT};"><strong>Actual:</strong> '
                        f'<span style="font-family:{_MONO};word-break:break-all;">'
                        f'{_esc(_value_text(assertion["actual"]))}</span></td></tr>\n'
                    )

            if not blocks:
                blocks.append(
                    '<tr><td style="padding:8px 0 0 0;font-size:13px;color:#374151;'
                    f'font-family:{_FONT};">Task failed.</td></tr>\n'
                )

            cards.append(
                '<tr><td style="padding:0 0 10px 0;">\n'
                '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
                'bgcolor="#fef2f2" style="border-collapse:collapse;background-color:#fef2f2;">\n'
                "<tr>\n"
                f'<td bgcolor="#fee2e2" width="4" style="background-color:#fee2e2;font-size:0;'
                'line-height:0;">&#160;</td>\n'
                '<td bgcolor="#fef2f2" style="padding:12px 14px;background-color:#fef2f2;'
                f'font-family:{_FONT};">\n'
                + _table_open()
                + "\n<tr>\n"
                f'<td style="font-size:14px;font-weight:bold;color:#991b1b;font-family:{_FONT};">'
                f'{_text(task.get("id"))} - {_text(task.get("name"))}</td>\n'
                "</tr>\n<tr>\n"
                f'<td style="padding:2px 0 0 0;font-size:12px;color:#7f1d1d;'
                f'font-family:{_FONT};word-break:break-all;">'
                f'{_text(task.get("method"))} {_text(task.get("url"))}</td>\n'
                "</tr>\n"
                + "".join(blocks)
                + "</table>\n"
                "</td>\n</tr>\n</table>\n"
                "</td></tr>\n"
            )

        return (
            "<tr>\n"
            f'<td style="padding:4px 24px 8px 24px;font-family:{_FONT};font-size:16px;'
            'font-weight:bold;color:#111827;">Failure details</td>\n'
            "</tr>\n"
            "<tr>\n"
            f'<td style="padding:0 24px 12px 24px;font-family:{_FONT};">\n'
            + _table_open()
            + "\n"
            + "".join(cards)
            + "</table>\n"
            "</td>\n</tr>\n"
        )

    def _skipped(self, data: dict[str, Any]) -> str:
        skipped = [
            task
            for task in (data.get("tasks") or [])
            if task.get("status") in ("SKIPPED", "CANCELLED")
        ]
        if not skipped:
            return ""
        rows: list[str] = []
        for task in skipped:
            status = str(task.get("status") or "")
            fg, bg = _STATUS_COLORS.get(status, ("#374151", "#f3f4f6"))
            reason = task.get("skip_reason") or status
            rows.append(
                '<tr bgcolor="#ffffff">\n'
                f'<td width="14%" align="center" valign="top" bgcolor="{bg}" '
                f'style="padding:8px 4px;background-color:{bg};border:1px solid #e5e7eb;'
                f"font-family:{_FONT};font-size:11px;font-weight:bold;color:{fg};\">"
                f"{_esc(status)}</td>\n"
                '<td width="34%" valign="top" bgcolor="#ffffff" '
                'style="padding:8px 10px;background-color:#ffffff;border:1px solid #e5e7eb;'
                f'font-family:{_FONT};font-size:12px;color:#111827;">'
                f'<strong>{_text(task.get("id"))}</strong>'
                f' <span style="color:#6b7280;">{_text(task.get("name"))}</span></td>\n'
                '<td width="52%" valign="top" bgcolor="#ffffff" '
                'style="padding:8px 10px;background-color:#ffffff;border:1px solid #e5e7eb;'
                f'font-family:{_FONT};font-size:12px;color:#374151;">{_esc(reason)}</td>\n'
                "</tr>\n"
            )
        return (
            "<tr>\n"
            f'<td style="padding:4px 24px 8px 24px;font-family:{_FONT};font-size:16px;'
            'font-weight:bold;color:#111827;">Skipped and cancelled</td>\n'
            "</tr>\n"
            "<tr>\n"
            f'<td style="padding:0 24px 20px 24px;font-family:{_FONT};">\n'
            + _table_open()
            + "\n<tr>\n"
            '<th align="center" bgcolor="#f1f5f9" style="padding:8px 4px;background-color:#f1f5f9;'
            f"border:1px solid #d1d5db;font-family:{_FONT};font-size:12px;color:#374151;\">Status</th>\n"
            '<th align="left" bgcolor="#f1f5f9" style="padding:8px 10px;background-color:#f1f5f9;'
            f"border:1px solid #d1d5db;font-family:{_FONT};font-size:12px;color:#374151;\">Request</th>\n"
            '<th align="left" bgcolor="#f1f5f9" style="padding:8px 10px;background-color:#f1f5f9;'
            f"border:1px solid #d1d5db;font-family:{_FONT};font-size:12px;color:#374151;\">Reason</th>\n"
            "</tr>\n"
            + "".join(rows)
            + "</table>\n"
            "</td>\n</tr>\n"
        )

    def _footer(self, data: dict[str, Any]) -> str:
        framework = data.get("framework") or {}
        version = framework.get("version", "")
        started = data.get("started_at") or ""
        note = "Generated by lyra"
        if version:
            note += f" {version}"
        if started:
            note += f" at {started}"
        return (
            "<tr>\n"
            '<td style="padding:16px 24px 20px 24px;border-top:1px solid #e5e7eb;'
            f"font-family:{_FONT};font-size:11px;color:#6b7280;line-height:16px;\">"
            f"{_esc(note)}</td>\n"
            "</tr>\n"
        )
