"""Builds docs/workflows-flow-animation.html from data.json and the real workflow YAML.

Usage (from anywhere):
    python scripts/diagrams/workflows/build.py          write docs/workflows-flow-animation.html
    python scripts/diagrams/workflows/build.py --check  exit 1 when the committed page differs

Before writing, the data is checked against the real .github/workflows files: every job and
step named by a stage must exist, every YAML step must be covered by a task, and every scenario
must be consistent. Nothing is written when a check fails.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DATA = HERE / "data.json"
ENGINE = HERE / "engine.html"
OUT = ROOT / "docs" / "workflows-flow-animation.html"
WORKFLOWS = ROOT / ".github" / "workflows"

OUTCOMES = ("succeeded", "failed", "skipped", "rejected", "canceled")
BLOCKING = ("failed", "rejected", "skipped", "canceled")
TRIGGERS = ("push", "pr", "manual", "schedule", "call")
PRIVACY = (
    (r"(?<!\d)\d{12}(?!\d)", "12-digit number"),
    (r"[\w.+-]+@[\w-]+\.\w{2,}", "email"),
)

Real = dict[tuple[str, str], dict[str, int]]


def get(node: Any, key: str) -> Any:
    """Value node of a mapping key in a composed YAML node, or None."""
    for k, v in getattr(node, "value", []):
        if k.value == key:
            return v
    return None


def job_steps(job: Any) -> dict[str, int]:
    """Step key -> 1-based YAML line. Key: the step name, else `uses` before the @, else #n."""
    steps: dict[str, int] = {}
    for n, st in enumerate(get(job, "steps").value):
        nm, us = get(st, "name"), get(st, "uses")
        key = nm.value if nm else (us.value.split("@")[0] if us else f"#{n + 1}")
        if key in steps:
            key = f"{key} #{n + 1}"
        steps[key] = st.start_mark.line + 1
    return steps


def read_workflows() -> tuple[Real, dict[str, list[str]]]:
    """Steps of every job with steps, and the local workflows each file calls."""
    real: Real = {}
    calls: dict[str, list[str]] = {}
    for f in sorted(WORKFLOWS.glob("*.y*ml")):
        root = yaml.compose(f.read_text(encoding="utf-8"))
        calls[f.name] = []
        for jk, jv in get(root, "jobs").value:
            use = get(jv, "uses")
            if use is not None:
                calls[f.name].append(use.value.split("/")[-1])
            else:
                real[(f.name, jk.value)] = job_steps(jv)
    return real, calls


def check_files(d: dict[str, Any], calls: dict[str, list[str]], err: list[str]) -> None:
    if set(d["files"]) != set(calls):
        only_d, only_y = set(d["files"]) - set(calls), set(calls) - set(d["files"])
        err.append(f"files differ: data-only {only_d}, yaml-only {only_y}")
    for f, x in d["files"].items():
        x["calls"] = list(dict.fromkeys(calls.get(f, [])))
        if not x.get("role") or not x.get("triggers"):
            err.append(f"{f}: role and triggers required")


def check_stages(d: dict[str, Any], real: Real, err: list[str]) -> None:
    covered: dict[tuple[str, str], set[str]] = {}
    for sid, s in d["stages"].items():
        key = (s["file"], s["job"])
        if key not in real:
            err.append(f"stage {sid}: job {key} not in YAML")
            continue
        if not s.get("summary"):
            err.append(f"stage {sid}: summary missing")
        if len(s["name"]) > 28:
            err.append(f"stage {sid}: name over 28 chars")
        if len(s["tasks"]) > 9:
            err.append(f"stage {sid}: {len(s['tasks'])} tasks; split into two stages (max 9)")
        for t in s["tasks"]:
            if len(t["t"]) > 34:
                err.append(f"stage {sid}: task label over 34 chars: {t['t']}")
            if not t.get("do"):
                err.append(f"stage {sid}: task '{t['t']}' needs 'do'")
            t["lines"] = []
            for st in t["steps"]:
                if st not in real[key]:
                    err.append(
                        f"stage {sid}: step '{st}' not in {key}; available: {list(real[key])}"
                    )
                else:
                    t["lines"].append(real[key][st])
                    covered.setdefault(key, set()).add(st)
    for key, steps in real.items():
        miss = set(steps) - covered.get(key, set())
        if miss:
            err.append(f"{key}: YAML steps not drawn: {sorted(miss)}")


def check_scenario(d: dict[str, Any], sc: dict[str, Any], used: set[str], err: list[str]) -> None:
    n = sc.get("id", "?")
    for k in ("group", "title", "desc", "result", "trigger", "stages"):
        if not sc.get(k):
            err.append(f"scenario {n}: {k} missing")
    if sc["trigger"]["type"] not in TRIGGERS:
        err.append(f"scenario {n}: bad trigger type")
    if sc["trigger"].get("entry") not in d["files"]:
        err.append(f"scenario {n}: trigger.entry must be a workflow file")
    by = {i["id"]: i for i in sc["stages"]}
    if len(by) != len(sc["stages"]):
        err.append(f"scenario {n}: duplicate instance ids")
    bad = [a for i in sc["stages"] for a in i.get("after", []) if a not in by]
    if bad:
        err.append(f"scenario {n}: unknown after {bad}")
        return

    def col(i: dict[str, Any]) -> int:
        return 1 + max(col(by[a]) for a in i["after"]) if i.get("after") else 0

    cells: dict[tuple[int, int], str] = {}
    jobs: dict[tuple[str, str, str], list[tuple[tuple[int, int], str]]] = {}
    for i in sc["stages"]:
        if i["stage"] not in d["stages"]:
            err.append(f"scenario {n}: unknown stage {i['stage']}")
            continue
        used.add(i["stage"])
        s = d["stages"][i["stage"]]
        cell = (col(i), i.get("lane", 0))
        if cell in cells:
            err.append(
                f"scenario {n}: {i['id']} and {cells[cell]} share column {cell[0]} lane {cell[1]}"
            )
        cells[cell] = i["id"]
        jobs.setdefault((s["file"], s["job"], i.get("run", "")), []).append((cell, i["id"]))
        o = i.get("outcome", "succeeded")
        if o not in OUTCOMES:
            err.append(f"scenario {n}: {i['id']} bad outcome {o}")
        if o == "failed" and not 0 <= i.get("failAt", -1) < len(s["tasks"]):
            err.append(f"scenario {n}: {i['id']} failed needs failAt (0-based task index)")
        if any(not 0 <= k < len(s["tasks"]) for k in i.get("skip", [])):
            err.append(f"scenario {n}: {i['id']} skip index out of range")
        blocked = any(by[a].get("outcome") in BLOCKING for a in i.get("after", []))
        if blocked and o != "skipped" and not i.get("always"):
            err.append(f"scenario {n}: {i['id']} runs after a failed/skipped stage")
    for job, lst in jobs.items():
        if len(lst) > 1:
            xs, ys = [c[0] for c, _ in lst], [c[1] for c, _ in lst]
            own = [z for _, z in lst]
            for c, iid in cells.items():
                inside = min(xs) <= c[0] <= max(xs) and min(ys) <= c[1] <= max(ys)
                if inside and iid not in own:
                    err.append(
                        f"scenario {n}: {iid} sits inside the frame of job {job}; change lane"
                    )


def render() -> tuple[str | None, list[str]]:
    """The page text, or None and the list of failures."""
    d: dict[str, Any] = json.loads(DATA.read_text(encoding="utf-8"))
    err: list[str] = []
    real, calls = read_workflows()
    check_files(d, calls, err)
    check_stages(d, real, err)
    used: set[str] = set()
    for sc in d["scenarios"]:
        check_scenario(d, sc, used, err)
    unused = set(d["stages"]) - used
    if unused:
        err.append(f"stages never used in a scenario: {sorted(unused)}")
    txt = json.dumps(d, ensure_ascii=False, indent=1)
    for pattern, what in PRIVACY:
        found = re.search(pattern, txt)
        if found:
            err.append(f"privacy: {what} found: {found.group()}")
    if err:
        return None, err
    html = ENGINE.read_text(encoding="utf-8")
    html = html.replace("__TITLE__", d["title"]).replace("/*DATA*/null", txt.replace("</", "<\\/"))
    return html.replace("\r\n", "\n"), []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="compare with the committed page, write nothing"
    )
    args = parser.parse_args(argv)
    html, err = render()
    if html is None:
        print("\n".join("FAIL " + e for e in err))
        return 1
    page = html.encode("utf-8")
    rel = OUT.relative_to(ROOT)
    if args.check:
        if not OUT.exists() or OUT.read_bytes() != page:
            print(
                f"FAIL {rel} differs from what the sources give; run build.py and commit the page"
            )
            return 1
        print(f"OK {rel} is up to date")
        return 0
    OUT.write_bytes(page)
    print(f"OK {rel} written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
