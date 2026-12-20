"""Evaluation inbound adapter: evals/cases.yaml -> Cases, console and JSON reports."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import yaml

from assistant_api.use_cases import SCORERS, Case, EvalReport


def load_cases(path: Path) -> list[Case]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    cases = []
    for item in raw["cases"]:
        checks = []
        for check in item["checks"]:
            ((name, arg),) = check.items()
            if name not in SCORERS:
                raise ValueError(f"case {item['id']}: unknown check {name!r}")
            checks.append((name, arg))
        cases.append(Case(item["id"], item["question"], tuple(checks)))
    return cases


def format_report(report: EvalReport) -> str:
    lines = [f"Evaluation run {report.run}", ""]
    for r in report.results:
        lines.append(f"{'PASS' if r.passed else 'FAIL'}  {r.case_id:<22} {r.seconds:>5.1f}s")
        lines += [f"        failed check: {n}" for n, ok in r.scores.items() if not ok]
    passed = sum(r.passed for r in report.results)
    lines += ["", f"Pass rate: {passed}/{len(report.results)} = {report.pass_rate:.0%}"]
    return "\n".join(lines)


def write_report(report: EvalReport, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{report.run}.json"
    body = {"run": report.run, "pass_rate": report.pass_rate,
            "results": [asdict(r) for r in report.results]}  # fmt: skip
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
