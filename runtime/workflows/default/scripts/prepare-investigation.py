#!/usr/bin/env python3
"""Dispatch mechanical checks to the resolver before requesting an investigation."""
import json
import sys

from initiative import bd, records
import write_scope


def prepare(task):
    meta = task.get("metadata") or {}
    target = meta.get("blocked_task")
    if not target or not meta.get("checksum"):
        return {}
    source = bd("show", target)[0]
    if source["status"] != "blocked" or source.get("updated_at") != meta.get("blocked_at"):
        return proposal("dismiss", "This block has changed.")
    if write_scope.linked(task):
        prior = records(task["id"]).get("investigate", {}).get("result", {})
        question = prior.get("question")
        if isinstance(question, dict) and (question.get("decision") or {}).get("kind") in (
                "extend_write_scope", "wait_for_task"):
            return proposal("apply_decision", prior["summary"])
    if (source.get("metadata") or {}).get("repair_report"):
        return {}
    if "action:review" in source.get("labels", []):
        review = records(target).get("review", {}).get("result", {})
        if review.get("verdict") == "blocked" and review.get("summary", "").startswith(
                ("Invalid review:", "Review repair exhausted:")):
            return proposal("repair_review", review["summary"])
    if "action:verify" in source.get("labels", []):
        proof = records(target).get("verify", {}).get("result", {})
        if proof.get("status") == "blocked" and proof.get("reason") == "Unit edited paths outside its plan":
            return proposal("reverify", proof["reason"])
    return {}


def proposal(action, summary):
    return dict(proposal=dict(action=action, summary=summary, fixes=[], question=None))


if __name__ == "__main__":
    print(json.dumps(prepare(bd("show", json.load(sys.stdin)["task"]["id"])[0])))
