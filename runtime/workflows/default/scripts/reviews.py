#!/usr/bin/env python3
"""Keep the same acceptance cases across development, review and corrections."""
import json
import sys

from findings import inventory, reconcile
from initiative import bd, check, records


def cases(unit):
    criteria = unit["acceptance_criteria"]
    # Preserve units planned before matrices were introduced.
    rows = unit.get("acceptance_matrix")
    if rows is None:
        rows = [dict(criterion=i, scenario=line, expected=line, check="Verify the original criterion")
                for i, line in enumerate(criteria, 1)]
    check(rows and {row["criterion"] for row in rows} == set(range(1, len(criteria) + 1)),
          "Matrix must cover every unit criterion using one-based indices")
    return [dict(row, case_id=f"C{i}", requirement=criteria[int(row["criterion"]) - 1])
            for i, row in enumerate(rows, 1)]


def context(meta):
    unit = bd("show", meta["unit"])[0]["metadata"]
    matrix = cases(unit)
    history = []
    children = bd("children", meta["unit"]) or []
    if meta["round"] > 1:
        for child in children:
            if "action:review" not in child.get("labels", []):
                continue
            number = child["metadata"]["round"]
            if number >= meta["round"]:
                continue
            report = records(child["id"])["review"]["result"]
            history.append(dict(round=number, task=child["id"], commit=report["reviewed_commit"],
                                verdict=report["verdict"], findings=report["findings"],
                                assessments=report.get("assessments", [])))
        history.sort(key=lambda item: item["round"])
        check([item["round"] for item in history] == list(range(1, meta["round"])),
              "Incomplete or duplicate unit review history")
    if meta.get("correction"):
        request = bd("show", meta["correction"])[0]
        lines = (request.get("acceptance_criteria") or "").splitlines()
        for i, line in enumerate([s for s in lines if s.strip()] or [request["description"]], 1):
            matrix.append(dict(case_id=f"R{meta['first_round']}.{i}", scenario=request["description"],
                               expected=line, check="Reproduce the correction and verify the fix"))
    for i, row in enumerate(meta.get("additional_cases", []), 1):
        matrix.append(dict(row, case_id=f"A{i}"))
    return dict(acceptance_matrix=matrix, review_history=history, finding_tickets=inventory(children))


def validate(report, acceptance_matrix, review_history, finding_tickets=()):
    expected = {case["case_id"] for case in acceptance_matrix}
    assessed = report["assessments"]
    check(len(assessed) == len(expected) and {a["case_id"] for a in assessed} == expected,
          "Assess every case exactly once: " + ", ".join(sorted(expected)))
    failed = {a["case_id"] for a in assessed if a["outcome"] == "failed"}
    check(failed == {f["case_id"] for f in report["findings"]},
          "Each failed case needs a finding and only failed cases may have findings")
    check(bool(failed) == (report["verdict"] == "changes_requested"),
          "Verdict contradicts the case assessments")
    prior = {a["case_id"]: a["outcome"] for h in review_history for a in h["assessments"]}
    for finding in report["findings"]:
        case = finding["case_id"]
        category = finding["category"]
        check((category == "initial") == (case not in prior),
              f"{case}: use initial only on first assessment")
    reconcile(report, finding_tickets)


def finish(task, report):
    if report["verdict"] in ("approved", "changes_requested"):
        try:
            meta = bd("show", task)[0]["metadata"]
            delivery = records(meta["development"])["develop"]
            check(report["repo"] == meta["repo"] and report["reviewed_run"] == delivery["run_id"]
                  and report["reviewed_commit"] == delivery["result"]["source_commit"],
                  "Review must match the delivered repository, run and commit")
            validate(report, **context(meta))
        except ValueError as error:
            # Keep the review open for intervention without spending a development round.
            return dict(report, verdict="blocked", summary=f"Invalid review: {error}", question=None)
    return report


if __name__ == "__main__":
    data = json.load(sys.stdin)
    print(json.dumps(finish(data["task"]["id"], data["input"])))
