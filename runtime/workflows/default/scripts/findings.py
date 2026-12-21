"""A finding is a passive Beads child. Only reviewed evidence can retire it."""
from initiative import bd, check, command


def inventory(children):
    return [dict(c["metadata"], id=c["id"], status=c["status"])
            for c in children if "role:finding" in c.get("labels", [])]


def affected_cases(item):
    value = item["case_id"]
    return value if isinstance(value, list) else [value]


def signature(case, detail):
    return case, " ".join(detail.casefold().split())


def reconcile(report, tickets):
    """Require one explicit disposition for every pending defect, even on approval."""
    known = {t["id"]: t for t in tickets}
    pending = {key for key, t in known.items() if t["status"] != "closed"}
    accounted = set()
    signatures = {signature(case, t["detail"]) for t in tickets for case in affected_cases(t)}
    for item in report["resolved"]:
        ref = item["ticket"]
        check(ref in pending and ref not in accounted, "Unknown or duplicate resolution " + ref)
        accounted.add(ref)
    reported = set()
    for item in report["findings"]:
        ref = item["ticket"]
        keys = {signature(case, item["detail"]) for case in affected_cases(item)}
        check(keys.isdisjoint(reported), "Duplicate finding in report")
        reported.update(keys)
        category = item["category"]
        if category in ("unresolved", "reopened"):
            check(ref in known and ref not in accounted
                  and set(affected_cases(known[ref])).intersection(affected_cases(item)),
                  "Use one existing ticket for the same defect and case")
            check((ref in pending) == (category == "unresolved"), "Finding status mismatch")
            accounted.add(ref)
        else:
            check(ref is None and keys.isdisjoint(signatures), "Duplicate finding or unexpected reference")
    check(pending <= accounted, "Missing dispositions for " + ", ".join(sorted(pending - accounted)))


def record(tickets, origin, commit, number, index, item):
    data = dict(unit=tickets.parent, origin=origin, detected_commit=commit, first_seen_round=number,
                case_id=item["case_id"], detail=item["detail"], severity=item["severity"],
                resolution=item["resolution"], category=item["category"], justification=item["justification"])
    if "disposition" in item:
        data.update(defect_origin=item["origin"], discovery=item["discovery"], disposition=item["disposition"])
    return tickets.add(f"finding-{origin}-{index}", "role:finding",
                       f"Finding · {', '.join(affected_cases(item))} · {item['detail'].splitlines()[0][:100]}", data,
                       brief=(f"{item['detail']}\n\n{item['justification']}\n{origin} @ {commit}",
                              [item["resolution"]]))


def transition(unit, ref, close, reason):
    ticket = bd("show", ref)[0]
    check(ticket["parent"] == unit and "role:finding" in ticket["labels"], "Foreign finding")
    if (ticket["status"] == "closed") != close:
        command("bd", "close" if close else "reopen", ref, "--if-revision", str(ticket["revision"]),
                "--reason", reason)


def apply(tickets, meta, report):
    """Replay the immutable review by ticket ID and ordinal after a process restart."""
    review, commit = meta["review"], report["reviewed_commit"]
    for entry in report["resolved"]:
        transition(tickets.parent, entry["ticket"], True, f"Verified by {review} @ {commit}. " + entry["evidence"])
    pending = []
    for i, item in enumerate(report["findings"], 1):
        ref = item["ticket"]
        if ref is None:
            ref = record(tickets, review, commit, meta["round"], i, item)
        else:
            transition(tickets.parent, ref, False, f"{review} @ {commit}. " + item["detail"])
        pending.append(ref)
    return pending
