"""Tiny client for TypeSafe's Jev, a fast model that answers typed questions about a state.

Bowser uses it to ground an agent's plan on the live page: "click the Send
button" becomes a Choice among the page's numbered elements, and "was the
message sent?" becomes a yes/no Noul. Each call takes a fraction of a second.
See https://docs.typesafe.ai/api.
"""

import http.client
import json
import os
import re
import threading
import time
import urllib.parse

CONFIG = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "bowser-computer")
# Jev is served by TypeSafe directly and through OpenRouter, with the same request shape.
PROVIDERS = (
    ("TYPESAFE_API_KEY", "typesafe-api-key", "https://api.typesafe.ai", "jev-latest"),
    ("OPENROUTER_API_KEY", "openrouter-api-key", "https://openrouter.ai/api", "~typesafe/jev-latest"),
)
MAX_OPTIONS = 255
# Words too common in element descriptions to tell elements apart.
FILLER = {"the", "a", "an", "to", "in", "on", "of", "for", "with", "and", "link", "button", "page", "screen", "item"}
# One kept-alive HTTPS connection per host: the browser daemon lives long, and a fresh TLS
# handshake would cost more than Jev's answer.
_connections = {}
_lock = threading.Lock()


class JevError(Exception):
    pass


def provider():
    """Return (key, base URL, model) from the first configured provider."""
    for variable, filename, base, model in PROVIDERS:
        key = os.environ.get(variable, "").strip()
        if not key:
            try:
                with open(os.path.join(CONFIG, filename), encoding="utf-8") as file:
                    key = file.read().strip()
            except OSError:
                continue
        if key:
            return key, os.environ.get("TYPESAFE_BASE_URL", base).rstrip("/"), os.environ.get("BOWSER_JEV_MODEL", model)
    raise JevError("Descriptive targets need Jev: set TYPESAFE_API_KEY or OPENROUTER_API_KEY, or save the key in "
                   f"{CONFIG}/typesafe-api-key or {CONFIG}/openrouter-api-key")


def post(base, path, body, key):
    url = urllib.parse.urlsplit(base)
    for attempt in range(2):
        connection = _connections.get(url.netloc)
        if connection is None:
            connection = _connections[url.netloc] = http.client.HTTPSConnection(url.netloc, timeout=20)
        try:
            connection.request("POST", url.path + path, body=body, headers={
                "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, response.getheader("retry-after"), response.read()
        except (OSError, http.client.HTTPException):
            connection.close()
            del _connections[url.netloc]  # The server dropped the idle connection; reconnect once.
            if attempt:
                raise


def warm():
    """Open the connection ahead of the first question (TLS setup costs about a second)."""
    try:
        _key, base, _model = provider()
        netloc = urllib.parse.urlsplit(base).netloc
        with _lock:
            if netloc not in _connections:
                connection = http.client.HTTPSConnection(netloc, timeout=20)
                connection.connect()
                _connections[netloc] = connection
    except (JevError, OSError):
        pass  # Jev is optional until a described target needs it.


def evaluate(state, questions):
    """Return the answers map for QUESTIONS asked about STATE."""
    key, base, model = provider()
    body = json.dumps({"state": state, "model": model, "questions": questions}).encode()
    for attempt in range(3):
        try:
            with _lock:
                status, retry_after, data = post(base, "/v1/systemone", body, key)
        except (OSError, http.client.HTTPException) as exc:
            raise JevError(f"Jev API unreachable: {exc}") from None
        if status == 429 and attempt < 2:
            time.sleep(min(float(retry_after or 1), 5))
            continue
        if status != 200:
            raise JevError(f"Jev API error {status}: {data.decode(errors='replace')[:300]}")
        return json.loads(data)["answers"]
    raise JevError("Jev API rate limit")


def pick(view, options, target, verb="click", plan=""):
    """Choose which numbered element TARGET describes.

    VIEW is the page as `look` shows it; OPTIONS maps element numbers to descriptions
    (the element's line plus where it sits). VERB is what the agent will do with it and
    PLAN the agent's whole plan with the current step marked. Returns (number or None,
    confidence, top candidates).
    """
    if len(options) >= MAX_OPTIONS:
        # Keep the elements that share the most words with the target.
        words = set(re.findall(r"\w+", target.lower())) - FILLER
        ranked = sorted(options, key=lambda n: -len(words & set(re.findall(r"\w+", options[n].lower()))))
        options = {n: options[n] for n in sorted(ranked[:MAX_OPTIONS - 1])}
    criteria = {str(number): text for number, text in options.items()}
    criteria["none"] = "No element on the page matches the target"
    instructions = {
        "action": verb,
        "target": target,
        "question": f"A browser agent wants to {verb} `target`. Which numbered element is it? The page lists "
                    'elements as [N] kind "name"; each option adds the text it shows, the page region and list '
                    "it sits in, where it is on screen, and where a link goes. Match what the target says it is "
                    "and where it says it is; answer none if no element fits.",
    }
    if plan:
        instructions["plan"] = plan
    answer = evaluate(view, {"target": {"type": "choice", "instructions": instructions, "criteria": criteria}})["target"]
    # Options that read exactly alike can't be told apart; count them as one answer.
    merged = {}
    for option, probability in answer["probabilities"].items():
        first = next(key for key in criteria if criteria[key] == criteria.get(option, option))
        merged[first] = merged.get(first, 0) + probability
    top = sorted(merged.items(), key=lambda item: -item[1])[:3]
    choice = next((key for key in criteria if criteria[key] == criteria.get(answer["choice"])), answer["choice"])
    twins = sum(1 for key in criteria if criteria[key] == criteria.get(choice))
    confidence = max(answer["confidence"], merged.get(choice, 0)) if twins > 1 else answer["confidence"]
    number = None if choice == "none" else int(choice)
    return number, confidence, top


def check(view, question):
    """Return the probability that the yes/no QUESTION holds for the page."""
    return evaluate(view, {"check": {"type": "noul", "instructions": question}})["check"]["noul"]
