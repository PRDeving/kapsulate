"""Common @ references for commands and informational notices."""
import json
import re


class InvalidMention(ValueError):
    """A rejection code safe to return to the dashboard."""


def workflow_mentions(message, *, strict=True):
    """Remove whole references, including quoted names, before parsing ticket IDs."""
    targets = {}

    def collect(match):
        kind, scope, token = match.groups()
        try:
            if not token or (scope and kind != "agent"):
                raise ValueError()
            name = json.loads(token) if token.startswith('"') else token.rstrip(".")
            if not name:
                raise ValueError()
        except ValueError:
            if not strict:
                return " "
            raise InvalidMention("unknown_" + kind) from None
        if kind == "agent":
            targets.setdefault("mentioned_agents", []).append(dict(name=name, scope=scope or ""))
        else:
            names = targets.setdefault(kind + "s", [])
            if name not in names:
                names.append(name)
        return " "

    # Accept a JSON string or a complete plain name followed by punctuation.
    # Keep the prefix mandatory so malformed references cannot become new tasks.
    token = r'("(?:[^"\\]|\\.)*"|[\w.-]+)'
    boundary = r'(?=$|\s|[,;!?)}\]]|[.:](?=\s|$))'
    prefix = r'(?<![\w@])@(hook|monitor|agent):'
    scope = r'(?:(workflow|system|monitors/[a-zA-Z0-9_-]+)/)?'
    rest = re.sub(prefix + '(?:' + scope + token + boundary + ')?', collect, message)
    return targets, rest


def ticket_mentions(message):
    # Kapsulate IDs have a prefix and a suffix. Preserve dotted child IDs and
    # leave email addresses, usernames and scoped packages in ordinary prompts.
    words = re.findall(r"(?<![\w@])@<?([a-zA-Z0-9][a-zA-Z0-9_.-]*)(?![\w@./-])", message)
    return list(dict.fromkeys(w.rstrip(".") for w in words if "-" in w or "_" in w))


def references(text, *, explicit=False):
    """Parse names only. A reference never schedules work or mutates a ticket."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Invalid notification reference")
    targets, rest = workflow_mentions(text, strict=explicit)
    refs = [dict(kind="hook", name=name) for name in targets.get("hooks", [])]
    refs.extend(dict(kind="monitor", name=name) for name in targets.get("monitors", []))
    refs.extend(dict(kind="agent", **agent) for agent in targets.get("mentioned_agents", []))
    if explicit:
        if re.fullmatch(r"@[a-zA-Z0-9][a-zA-Z0-9_.-]{0,199}", text):
            return [dict(kind="ticket", name=text[1:])]
        if len(refs) != 1 or rest != " ":
            raise ValueError("Use @ID, @hook:name, @monitor:name or @agent:name")
    else:
        refs.extend(dict(kind="ticket", name=name) for name in ticket_mentions(rest))
    return refs
