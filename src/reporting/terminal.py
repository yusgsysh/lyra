"""Rich terminal report and per-run summary."""

from __future__ import annotations

from typing import Any

from lyra.core.result import RunResult, TaskStatus
from lyra.reporting.base import Reporter, sanitize_task
from lyra.utils.redaction import Redactor
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

_STATUS_STYLES = {
    TaskStatus.PASSED: "bold green",
    TaskStatus.FAILED: "bold red",
    TaskStatus.SKIPPED: "yellow",
    TaskStatus.CANCELLED: "magenta",
    TaskStatus.PENDING: "dim",
    TaskStatus.RUNNING: "cyan",
}


def _duration(ms: float) -> str:
    if ms >= 1000:
        return f"{ms / 1000.0:.2f}s"
    return f"{ms:.1f}ms"


def _value_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        import json

        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):  # pragma: no cover
        return str(value)


class TerminalReporter(Reporter):
    format_name = "terminal"

    def __init__(self, console: Console | None = None) -> None:
        self.console = console if console is not None else Console(markup=False, highlight=False)

    def _summary_table(self, result: RunResult) -> Table:
        table = Table.grid(padding=(0, 2))
        table.add_column(justify="right", style="bold")
        table.add_column()
        counts = result.counts
        table.add_row("Total", str(counts["total"]))
        table.add_row("Passed", Text(str(counts["passed"]), style="green"))
        table.add_row("Failed", Text(str(counts["failed"]), style="red" if counts["failed"] else "green"))
        table.add_row("Skipped", Text(str(counts["skipped"]), style="yellow" if counts["skipped"] else "green"))
        table.add_row(
            "Cancelled",
            Text(str(counts["cancelled"]), style="magenta" if counts["cancelled"] else "green"),
        )
        table.add_row("Duration", _duration(result.duration_ms))
        return table

    def _task_table(self, result: RunResult, redactor: Redactor) -> Table:
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column("Status", no_wrap=True)
        table.add_column("ID", style="bold")
        table.add_column("Name")
        table.add_column("HTTP", justify="right")
        table.add_column("Duration", justify="right")
        for task in result.tasks:
            data = sanitize_task(task, redactor)
            style = _STATUS_STYLES.get(task.status, "")
            table.add_row(
                Text(task.status.value, style=style),
                Text(str(data["id"])),
                Text(str(data["name"])),
                Text(str(data["response_status"]) if data["response_status"] is not None else "-"),
                Text(_duration(task.duration_ms)),
            )
        return table

    def _failure_panels(self, result: RunResult, redactor: Redactor) -> list[Panel]:
        panels: list[Panel] = []
        for task in result.tasks:
            if task.status is not TaskStatus.FAILED:
                continue
            data = sanitize_task(task, redactor)
            lines: list[Text] = []
            url = data["url"]
            lines.append(
                Text.assemble(
                    (f"{task.method} ", "bold"),
                    (str(url), ""),
                )
            )
            for error in data["errors"]:
                prefix = f"[{error['category']}"
                if error.get("phase"):
                    prefix += f"/{error['phase']}"
                prefix += f"] {error['type']}: {error['message']}"
                lines.append(Text(prefix, style="red"))
                traceback = error.get("traceback")
                if traceback:
                    for tb_line in str(traceback).splitlines():
                        lines.append(Text("  " + tb_line, style="dim"))
            for assertion in data["assertions"]:
                if assertion["passed"]:
                    continue
                target_label = (
                    assertion["kind"]
                    if assertion["kind"] == assertion["target"]
                    else f"{assertion['kind']} {assertion['target']}"
                )
                parts = [f"Assertion failed ({target_label}): {assertion['message']}"]
                if assertion["expected"] is not None:
                    parts.append(f"  expected: {_value_text(assertion['expected'])}")
                if assertion["actual"] is not None:
                    parts.append(f"  actual:   {_value_text(assertion['actual'])}")
                lines.append(Text("\n".join(parts), style="red"))
            if not lines:
                lines.append(Text("Task failed", style="red"))
            panels.append(
                Panel(
                    Group(*lines),
                    title=Text(f"{data['id']} - {data['name']}", style="bold red"),
                    title_align="left",
                    border_style="red",
                )
            )
        return panels

    def _non_passed_notes(self, result: RunResult, redactor: Redactor) -> list[Text]:
        notes: list[Text] = []
        for task in result.tasks:
            if task.status in (TaskStatus.SKIPPED, TaskStatus.CANCELLED):
                reason = redactor.redact_text(task.skip_reason or task.status.value)
                notes.append(
                    Text(
                        f"{task.status.value}: {redactor.redact_text(task.task_id)} - {reason}",
                        style=_STATUS_STYLES.get(task.status, ""),
                    )
                )
        return notes

    def render(self, result: RunResult, redactor: Redactor) -> str:
        """Build the terminal report as plain text (used by tests)."""

        import io

        stream = io.StringIO()
        console = Console(
            file=stream,
            width=self.console.width,
            markup=False,
            highlight=False,
            color_system=None,
        )
        self._print(console, result, redactor)
        return stream.getvalue()

    def _print(self, console: Console, result: RunResult, redactor: Redactor) -> None:
        header = Text()
        header.append("Project: ", style="bold")
        header.append(redactor.redact_text(result.project_name))
        header.append("  |  Environment: ", style="bold")
        header.append(result.environment or "-")
        header.append("  |  Mode: ", style="bold")
        header.append(result.mode or "full")
        header.append("  |  Workers: ", style="bold")
        header.append(str(result.workers))
        console.print(header)
        console.print(self._summary_table(result))
        console.print()
        console.print(self._task_table(result, redactor))
        notes = self._non_passed_notes(result, redactor)
        if notes:
            console.print()
            for note in notes:
                console.print(note)
        panels = self._failure_panels(result, redactor)
        if panels:
            console.print()
            for panel in panels:
                console.print(panel)
        console.print()
        if result.timed_out:
            console.print(
                Text("Run timeout exceeded; pending tasks were cancelled.", style="bold magenta")
            )
        if result.success:
            console.print(
                Text(
                    f"PASSED - {result.passed_count}/{result.total} requests passed in {_duration(result.duration_ms)}",
                    style="bold green",
                )
            )
        else:
            console.print(
                Text(
                    f"FAILED - {result.failed_count} failed, {result.skipped_count} skipped, "
                    f"{result.cancelled_count} cancelled, {result.passed_count}/{result.total} passed "
                    f"in {_duration(result.duration_ms)}",
                    style="bold red",
                )
            )

    def report(self, result: RunResult, redactor: Redactor) -> None:
        """Print the terminal report to the configured console."""

        self._print(self.console, result, redactor)
