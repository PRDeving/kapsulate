"""Validate workflow and monitor definitions before activating their hooks."""
import itertools
import json
import re
from pathlib import Path

import jsonschema
import yaml

from .references import references

CLASSIFIER = "task-classifier"
SPECIALIST = "workflow-specialist"
ASSISTANT = "ticket-assistant"
OPERATIONS = "operations"
SYSTEM_OUTPUTS = {CLASSIFIER: "classifier.json", SPECIALIST: "specialist.json", OPERATIONS: "operation.json"}
SYSTEM_LABELS = {"role:authentication", "action:classify", "action:configure", "action:operate",
                 "role:operation", "role:operation-request", "role:split-request"}


def engine_task(issue):
    labels = issue.get("labels") or []
    return issue.get("issue_type") == "task" and (not labels or bool(SYSTEM_LABELS.intersection(labels)))


class Loader(yaml.SafeLoader):
    # YAML 1.2: 'on' is a string.
    yaml_implicit_resolvers = {
        key: [(tag, pattern) for tag, pattern in rules if not tag.endswith(":bool")]
        for key, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        require(len(result) == len(node.value), f"Duplicate key at {node.start_mark}")
        return result


Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile("^(true|false)$"), list("tf"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields(obj, allowed, required=()):
    require(isinstance(obj, dict), f"Expected an object: {obj}")
    extra = obj.keys() - set(allowed.split())
    missing = set(required) - obj.keys()
    require(not extra and not missing, f"Unknown fields {extra}, missing {missing}")


def prefix(label):
    return label.partition(":")[0] if ":" in label else None


def valid(labels):
    keys = [prefix(label) for label in set(labels) if ":" in label]
    return len(keys) == len(set(keys))


def change(labels, operation):
    add = set(operation.get("add", []))
    replaced = {prefix(label) for label in add if ":" in label}
    keep = set(labels) - set(operation.get("remove", []))
    return sorted(add | {label for label in keep if prefix(label) not in replaced})


def matches(selector, issue):
    labels = set(issue.get("labels") or [])
    rule = selector.get("labels", {})
    return (valid(labels)
            and all(issue.get("issue_type" if k == "type" else k) == v
                    for k, v in selector.items() if k not in ("labels", "sort"))
            and set(rule.get("every", [])) <= labels
            and ("any" not in rule or bool(labels.intersection(rule["any"])))
            and not labels.intersection(rule.get("none", []))
            and rule.get("count", len(labels)) == len(labels))


def witness(*selectors):
    """Choose one witness per disjunction. Fresh simple labels can fill any exact count."""
    for k in ("type", "priority", "status", "from", "to", "hook", "agent"):
        if len({s[k] for s in selectors if k in s}) > 1:
            return None
    rules = [s.get("labels", {}) for s in selectors]
    counts = {r["count"] for r in rules if "count" in r}
    if len(counts) > 1:
        return None
    required = {v for r in rules for v in r.get("every", [])}
    forbidden = {v for r in rules for v in r.get("none", [])}
    for terms in itertools.product(*(r["any"] for r in rules if "any" in r)):
        labels = required.union(terms)
        if valid(labels) and not labels & forbidden and (not counts or len(labels) <= min(counts)):
            return sorted(labels)
    return None


def seconds(value):
    match = re.fullmatch(r"([1-9]\d*)([smh])", str(value))
    require(match, f"Invalid duration: {value}")
    return int(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2]]


def limits(config):
    values = config.get("limits", {})
    fields(values, "timeout concurrency max_runs_per_task")
    for k, v in values.items():
        if k == "timeout":
            seconds(v)
        else:
            require(type(v) is int and v > 0, f"Invalid limit: {k}")


def labels(rule, modify=False):
    fields(rule, "add remove" if modify else "every any none count")
    for k, values in rule.items():
        if k == "count":
            require(type(values) is int and values >= 0, "count must be >= 0")
        else:
            require(isinstance(values, list) and (values or k != "any") and all(
                isinstance(s, str) and re.fullmatch(r"[^:\s,]+(?::[^\s,]+)?", s)
                for s in values), f"Invalid labels: {values}")
    if modify:
        require(valid(rule.get("add", [])), "Two values for one prefix")
    else:
        require(witness({"labels": rule}) is not None, f"Unsatisfiable filter: {rule}")


EVENTS = set("task.created task.entered task.exited task.transitioned task.available "
             "task.blocked task.unblocked task.assigned task.commented task.children_completed "
             "task.answered run.started run.completed run.failed run.invalid_output "
             "run.timeout run.cancelled".split())


def file(root, name):
    path = (root / name).resolve()
    require(path.is_relative_to(root.resolve()) and path.is_file(), f"Invalid file: {name}")
    return path


def schema(path):
    value = json.loads(path.read_text())
    jsonschema.Draft202012Validator.check_schema(value)
    return value


def check_action(action, root, agents, outcome=False, monitor=False):
    keys = ("transition", "sequence", "ask", "create_subtasks", "create_tasks", "notify", "noop") if outcome else (
        "agent", "script", "transition", "parallel", "sequence")
    if monitor:
        keys = ("create_tasks", "sequence", "notify", "noop") if outcome else ("agent", "script", "parallel", "sequence")
    fields(action, " ".join(keys) + ("" if outcome else " output instructions name prepare"))
    require(len(action.keys() & set(keys)) == 1, f"Ambiguous action: {action}")
    if "agent" in action:
        require(action["agent"] in agents, f"Unknown agent: {action['agent']}")
    if "prepare" in action:
        require("agent" in action, "prepare requires an agent")
        fields(action["prepare"], "script output", ["script", "output"])
        check_action(action["prepare"], root, agents)
    if "script" in action:
        file(root, action["script"])
    if "output" in action:
        schema(file(root, action["output"]))
    if "transition" in action:
        t = action["transition"]
        fields(t, "status labels unassign defer")
        if "defer" in t:
            require(seconds(t["defer"]) >= 60 and t.get("unassign") and t.get("status") == "open",
                    "defer requires at least 60s, open status and unassign")
        labels(t.get("labels", {}), True)
        require(t and type(t.get("unassign", False)) is bool, "Invalid transition")
    for key in ("sequence", "parallel"):
        if key in action:
            children = action[key]
            require(isinstance(children, list) and children, "Empty composition")
            names = set()
            for item in children:
                if not outcome:
                    require("output" in item and "name" in item and item["name"] not in names,
                            "Each step needs a unique name and an output")
                    names.add(item["name"])
                    require("transition" not in item, "Apply transitions in outcomes")
                check_action(item, root, agents, outcome, monitor)
    if "noop" in action:
        require(action["noop"] is True, "noop requires true")
    if "create_tasks" in action:
        options = action["create_tasks"]
        fields(options, "from identity type priority labels duplicate", ["from", "identity"])
        for key in ("from", "identity", "type"):
            require(isinstance(options.get(key, "task"), str) and options.get(key, "task").strip(),
                    f"create_tasks requires a valid {key}")
        require(options.get("duplicate", "while_open") in ("while_open", "ignore", "always"),
                "Invalid duplicate policy")
        if "priority" in options:
            require(type(options["priority"]) is int and 0 <= options["priority"] <= 4, "Invalid priority")
        labels(options.get("labels", {}), True)
    if "create_subtasks" in action:
        fields(action["create_subtasks"], "from type labels serial_by", ["from"])
        if "serial_by" in action["create_subtasks"]:
            key = action["create_subtasks"]["serial_by"]
            require(isinstance(key, str) and key.strip(), "serial_by requires a field name")
        labels(action["create_subtasks"].get("labels", {}), True)
    if "ask" in action:
        fields(action["ask"], "from", ["from"])
    if "notify" in action:
        fields(action["notify"], "from format ref", ["from"])
        if "ref" in action["notify"]:
            references(action["notify"]["ref"], explicit=True)
        require(action["notify"].get("format", "text") in ("text", "html"), "notify accepts text or html format")
        key = action["notify"]["from"]
        require(isinstance(key, str) and key.strip(), "notify requires a text field")


def waves(action, path=()):
    """Group independent leaves by stage. Sequence boundaries are barriers."""
    if isinstance(action, list):
        return [wave for step in action for wave in waves(step)]
    if "sequence" in action:
        return [wave for child in action["sequence"]
                for wave in waves(child, path + (child["name"],))]
    if "parallel" in action:
        branches = [waves(child, path + (child["name"],)) for child in action["parallel"]]
        return [list(itertools.chain.from_iterable(group))
                for group in itertools.zip_longest(*branches, fillvalue=[])]
    return [[]] if "transition" in action else [[(path, action)]]


def slots(action):
    return [[item.get("agent") for _, item in stage] for stage in waves(action)]


def check_run(hook, root, agents, monitor, system):
    steps = hook["run"]
    if isinstance(steps, dict) and steps.get("agent") in SYSTEM_OUTPUTS:
        require(system and "claim" in hook and "recovery" not in hook,
                "Only the engine can run system agents in its hooks")
        require(set(steps) == {"agent"} and "output" not in hook and hook.get("outcomes"),
                "Use only agent in run and declare outcomes for the system agent")
        hook["output"] = SYSTEM_OUTPUTS[steps["agent"]]
        schema(file(Path(__file__).parent, hook["output"]))
        return
    if not isinstance(steps, list):
        require("output" in hook, "Missing hook output")
        schema(file(root, hook["output"]))
        check_action(steps, root, agents, monitor=monitor)
        return
    require(steps, "run cannot be empty")
    for index, step in enumerate(steps):
        require(isinstance(step, dict) and "output" in step, "Each run step requires an output")
        require("transition" not in step and "sequence" not in step and "prepare" not in step,
                "Use script, agent or parallel steps in run and transitions in outcomes")
        if "workspace" in step:
            require(step["workspace"] == "input" and "agent" in step and index and "script" in steps[index-1],
                    "workspace: input requires a script immediately before the agent")
        if "reuse_from" in step or "references" in step:
            require("agent" in step and index and "script" in steps[index-1],
                    "Agent input bindings require a preceding script")
            require(isinstance(step.get("reuse_from", "_"), str) and step.get("reuse_from", "_"),
                    "Expected a prepared result field")
            refs = step.get("references", {})
            require(isinstance(refs, dict) and all(isinstance(k, str) and k.count(".") == 1
                    and isinstance(v, str) and v for k, v in refs.items()), "Invalid reference bindings")
        check_action({k: v for k, v in step.items() if k not in ("workspace", "reuse_from", "references")},
                     root, agents, monitor=monitor)
    require(hook.get("output", steps[-1]["output"]) == steps[-1]["output"], "The output must match the final step")
    hook["output"] = steps[-1]["output"]


def outcome_steps(action):
    if "sequence" in action:
        for item in action["sequence"]:
            yield from outcome_steps(item)
    else:
        yield action


def check_outcomes(hook, root, agents, monitor):
    conditions = []
    for branch in hook.get("outcomes", []):
        cond = branch["when"]
        if isinstance(cond, str):
            require(cond.strip() and not conditions and len(hook["outcomes"]) == 1,
                    "A collection condition requires a single branch")
        else:
            require(isinstance(cond, dict) and all(any(k in c and c[k] != v for k, v in cond.items())
                                                    for c in conditions), f"Ambiguous outcomes in {hook['name']}")
        action = {k: v for k, v in branch.items() if k != "when"}
        check_action(action, root, agents, True, monitor)
        if "claim" in hook:
            steps = list(outcome_steps(action))
            if isinstance(cond, str) or any("create_tasks" in s or "noop" in s or "notify" in s for s in steps):
                require(not isinstance(cond, str) and any("transition" in s or "ask" in s for s in steps),
                        "A hook with a claim must resolve the reservation using transition or ask")
        conditions.append(cond)


def load_engine():
    return load(Path(__file__).parent, system=True)


def load(root, *, monitor=False, global_limit=6, system=False):
    root = Path(root)
    filename = "engine.yaml" if system else "monitor.yaml" if monitor else "workflow.yaml"
    config = yaml.load(file(root, filename).read_text(), Loader=Loader)
    if monitor:
        fields(config, "name description enabled agents hooks limits", ["name", "hooks"])
        require(config["name"] == root.name and re.fullmatch(r"[a-zA-Z0-9_-]+", root.name),
                "Monitor name must match its directory")
        require(type(config.get("enabled", True)) is bool, "enabled must be a boolean")
        config.setdefault("agents", {})
        require(config["hooks"], "Monitor has no hooks")
    else:
        fields(config, "name agents hooks limits", ["agents", "hooks"])
    limits(config)
    cap = config.get("limits", {}).get("concurrency", global_limit)
    global_limit = min(global_limit, cap) if monitor else cap
    agents = config["agents"]
    require(isinstance(agents, dict) and isinstance(config["hooks"], list), "Invalid agents or hooks")
    for name, agent in agents.items():
        require(name not in SYSTEM_OUTPUTS and name != ASSISTANT, "Reserved name")
        fields(agent, "runner model prompt skills limits", ["runner", "model", "prompt"])
        require(agent["runner"] in ("claude", "codex") and agent["model"], f"Invalid runner: {name}")
        file(root, agent["prompt"])
        for skill in agent.get("skills", []):
            file(root, f"skills/{skill}/SKILL.md")
        limits(agent)
    # Validate user selectors against the reserved routes as well as each other.
    hooks = {} if monitor or system else load_engine()["hooks"]
    for h in config["hooks"]:
        fields(h, "name on run output outcomes limits" + ("" if monitor else " when claim recovery"),
               ["name", "on", "run"])
        name = h["name"]
        require(isinstance(name, str) and name and name not in hooks, f"Invalid or duplicate hook: {name}")
        if monitor:
            require(re.fullmatch(r"[a-zA-Z0-9_-]+", name), "Invalid hook name")
            fields(h["on"], "every", ["every"])
            seconds(h["on"]["every"])
            h["monitor"] = config["name"]
        else:
            require(h["on"] in EVENTS, f"Unknown event: {name}")
        limits(h)
        check_run(h, root, agents, monitor, system)
        if system:
            h["system"] = True
        check_outcomes(h, root, agents, monitor)
        for stage in slots(h["run"]):
            require(len(stage) <= global_limit,
                    f"{name} exceeds global concurrency")
            for agent in set(stage) - {None}:
                cap = agents.get(agent, {}).get("limits", {}).get("concurrency")
                require(not cap or stage.count(agent) <= cap, f"{name} exceeds concurrency for {agent}")
        if monitor:
            hooks[name] = h
            continue
        if "recovery" in h:
            fields(h["recovery"], "script output interruptions_only", ["script", "output"])
            if "interruptions_only" in h["recovery"]:
                require(h["recovery"].pop("interruptions_only") is True and "claim" in h,
                        "Interrupt recovery requires a claimed task")
                h["interruptions_only"] = True
            check_action(h["recovery"], root, agents)
        when = h.get("when", {})
        fields(when, "labels type priority status from to agent hook")
        labels(when.get("labels", {}))
        if "claim" in h:
            claim = h["claim"]
            require(h["on"] == "task.available" and not when, "Use claim to select available work")
            fields(claim, "labels type priority sort")
            labels(claim.get("labels", {}))
            if not system:
                require(witness(claim, {"type": "task", "labels": {"count": 0}}) is None,
                        f"{name} conflicts with engine intake. Use action:initialize to receive requests")
            require(claim.get("sort", "priority") in ("priority", "oldest", "hybrid"), "Invalid order")
        selector = h.get("claim", when)
        for other in hooks.values():
            if other["on"] != h["on"]:
                continue
            previous = other.get("claim", other.get("when", {}))
            example = witness(previous, selector)
            if example is not None:
                fields_in_common = {k: v for k, v in (previous | selector).items() if k != "sort"}
                count = fields_in_common.get("labels", {}).get("count")
                fields_in_common["labels"] = example
                if count is not None:
                    fields_in_common["labels.count"] = count
                raise ValueError(f"Conflict between {other['name']} and {name} on {h['on']}: {fields_in_common}")
        hooks[name] = h
    return dict(config, hooks=hooks)
