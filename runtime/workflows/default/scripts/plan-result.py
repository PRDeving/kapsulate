#!/usr/bin/env python3
"""Publish a full plan after merging only the requested unit amendments."""
import json
import sys

from initiative import bd, records
from planning import amend

data = json.load(sys.stdin)
meta = bd("show", data["task"]["id"])[0]["metadata"]
previous = records(meta["previous_plan"])["plan"]["result"] if meta.get("previous_plan") else None
print(json.dumps(amend(previous, data["input"], meta.get("targets", []))))
