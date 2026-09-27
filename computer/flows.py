"""Saved flows: action plans that worked once, replayed by name.

All flows live in one small JSON file. A flow keeps its actions with {{placeholders}}
for the parts that change between runs. When a description names its element outright
("the Send button"), the flow also keeps the element it matched, so a replay can click
it without asking Jev again.
"""

import json
import os
import re
import time

import profiles

FILE = os.path.join(profiles.DATA, "flows.json")
LIMIT = 100  # Least recently used flows beyond this are dropped.
PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
TARGET_KEYS = ("click", "into", "at", "hover", "select", "upload")
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
QUOTED = re.compile(r'"([^"]*)"')


class FlowError(Exception):
    pass


def load():
    try:
        with open(FILE, encoding="utf-8") as file:
            flows = json.load(file)
        return flows if isinstance(flows, dict) else {}
    except (OSError, ValueError):
        return {}


def store(flows):
    if len(flows) > LIMIT:
        keep = sorted(flows, key=lambda name: flows[name].get("used", 0))[-LIMIT:]
        flows = {name: flows[name] for name in keep}
    os.makedirs(os.path.dirname(FILE), mode=0o700, exist_ok=True)
    partial = FILE + ".partial"
    with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump(flows, file, ensure_ascii=False, separators=(",", ":"))
    os.replace(partial, FILE)


def placeholders(value):
    return set(PLACEHOLDER.findall(json.dumps(value, ensure_ascii=False)))


def fill(value, values):
    """Replace {{name}} in every string inside VALUE."""
    if isinstance(value, str):
        def replace(match):
            if match.group(1) not in values:
                raise FlowError(f"missing value for {{{{{match.group(1)}}}}}")
            return str(values[match.group(1)])
        return PLACEHOLDER.sub(replace, value)
    if isinstance(value, list):
        return [fill(item, values) for item in value]
    if isinstance(value, dict):
        return {key: fill(item, values) for key, item in value.items()}
    return value


def expand(actions):
    """Replace each {"flow": NAME, "with": {...}} action with that flow's filled actions.

    Returns (actions, names of the flows used).
    """
    flows, expanded, used = None, [], []
    for action in actions:
        if not (isinstance(action, dict) and "flow" in action):
            expanded.append(action)
            continue
        flows = load() if flows is None else flows
        name = str(action["flow"])
        if name not in flows:
            raise FlowError(f"no saved flow {name!r}. Saved: {', '.join(sorted(flows)) or 'none'}")
        expanded += fill(flows[name]["actions"], action.get("with") or {})
        used.append(name)
    return expanded, used


def check_savable(actions):
    for action in actions:
        if isinstance(action, dict) and "flow" in action:
            raise FlowError("a saved flow cannot contain another flow; save the plain actions")
        for key in TARGET_KEYS:
            target = action.get(key) if isinstance(action, dict) else None
            if isinstance(target, int) or (isinstance(target, str) and target.strip().isdigit()):
                raise FlowError(f"describe targets in a saved flow ({key}: {target!r} is an element number, "
                                "which changes between visits)")


def names_element(target, element):
    """Whether TARGET names ELEMENT outright, as "the Send button" names button "Send".

    Only such targets keep a hint: "the first result" or "the conversation with
    {{person}}" can mean a different element on the next run.
    """
    label = QUOTED.search(element or "")
    return (isinstance(target, str) and not placeholders(target) and label is not None
            and label.group(1).strip().lower() in target.lower() and bool(label.group(1).strip()))


def remember(name, actions, picked, note=""):
    """Save ACTIONS (with placeholders) as NAME, keeping what fixed targets matched."""
    if not NAME.fullmatch(name):
        raise FlowError("flow names use lowercase letters, digits, - and _")
    saved = []
    for number, action in enumerate(actions):
        action = {key: value for key, value in action.items() if key != "hint"}
        target = next((action[key] for key in TARGET_KEYS if key in action), None)
        if number in picked and names_element(target, picked[number]):
            action["hint"] = picked[number]
        saved.append(action)
    flows = load()
    flows[name] = {"actions": saved, "params": sorted(placeholders(actions)), "note": note,
                   "used": time.time(), "runs": flows.get(name, {}).get("runs", 0)}
    store(flows)


def mark_used(names):
    flows = load()
    for name in names:
        if name in flows:
            flows[name]["used"] = time.time()
            flows[name]["runs"] = flows[name].get("runs", 0) + 1
    store(flows)


def listing():
    flows = load()
    if not flows:
        return "No saved flows. Save a working plan with act save_as."
    lines = []
    for name in sorted(flows, key=lambda name: -flows[name].get("used", 0)):
        flow = flows[name]
        params = " ".join(f"{param}=…" for param in flow.get("params", []))
        lines.append(f"{name} {params}".rstrip() + (f" — {flow['note']}" if flow.get("note") else ""))
    return "\n".join(lines)
