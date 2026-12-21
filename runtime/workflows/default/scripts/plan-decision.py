#!/usr/bin/env python3
"""Derive the gate from actionable severity, independent of the model's vote."""
import json
import sys

from initiative import bd
from planning import classify, history

data = json.load(sys.stdin)
meta = bd("show", data["task"]["id"])[0]["metadata"]
print(json.dumps(classify(history(meta.get("reviews", [])), data["input"])))
