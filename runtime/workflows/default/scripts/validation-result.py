#!/usr/bin/env python3
import json
import sys

from validation import finish

data = json.load(sys.stdin)
print(json.dumps(finish(data["task"]["id"], data["input"])))
