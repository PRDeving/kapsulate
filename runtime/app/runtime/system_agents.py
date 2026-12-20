"""Persistent runner and model settings for built-in agents."""
import os
import tempfile
from pathlib import Path

import yaml

from .config import ASSISTANT, CLASSIFIER, OPERATIONS, SPECIALIST, Loader, fields, require


def agent(name, settings):
    selection = dict(runner=settings["runner"], model=settings["model"])
    if name == CLASSIFIER:
        return dict(selection, prompt="classifier.md", skills=[], limits=dict(concurrency=2, timeout="5m"))
    if name == OPERATIONS:
        return dict(selection, prompt="operations.md", skills=[], limits=dict(concurrency=1, timeout="30m"))
    if name == ASSISTANT:
        return dict(selection, prompt="tickets.md", skills=[], limits=dict(concurrency=2, timeout="5m"))
    require(name == SPECIALIST, "Unknown system agent")
    return dict(selection, prompt="specialist.md", skills=["workflow-management"], limits=dict(concurrency=1))


def validate(settings):
    fields(settings, "runner model", ["runner", "model"])
    require(settings["runner"] in ("claude", "codex"), "Invalid runner. Use claude or codex")
    model = settings["model"]
    require(isinstance(model, str) and model and not model.startswith("-")
            and not any(c.isspace() for c in model) and model.isprintable(), "Invalid model")
    return settings


def read(state, name):
    path = state / (name + ".yaml")
    try:
        return validate(yaml.load(path.read_text(), Loader=Loader))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def configure(state, name, runner=None, model=None):
    """Seed once. A partial edit must never silently select another provider."""
    path = state / (name + ".yaml")
    if runner is None and model is None:
        if not path.exists() and not path.is_symlink():
            state.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                with path.open("x") as stream:
                    stream.write(Path(__file__).with_name(path.name).read_text())
            except FileExistsError:
                pass
        return read(state, name)
    require(runner is not None and model is not None, "Specify --runner and --model together")
    settings = validate(dict(runner=runner, model=model))
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=state, mode="w", delete=False) as tmp:
        yaml.safe_dump(settings, tmp, sort_keys=False)
    os.replace(tmp.name, path)
    return settings
