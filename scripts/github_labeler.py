"""Conservative labels for Issues and PRs; no PR-head code.

Topic labels: additive, only when an Issue/PR is opened.
State labels HOLD/BLOCKED: synchronized from explicit body markers on
opened/edited/reopened, and for dependents when a blocking item closes.
"""
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

TITLE_RULES = {
    "chess": r"\b(?:chess|szach\w*|uci|parti\w*|turniej\w*)\b",
    "ci": r"\b(?:ci|github actions|workflow\w*|gradle|build\w*|kompilac\w*)\b",
    "ui": r"\b(?:ui|ux|gui|interfejs\w*|ekran\w*|panel\w*)\b",
    "models": r"\b(?:gguf|llama\.cpp|inferen\w*|model\w*|qwen\w*|mobilellm\w*|lfm2)\b",
    "lora": r"\b(?:lora|fine[- ]?tun\w*)\b",
    "worker": r"\bworker\w*\b",
    "worker-android": r"\b(?:android|apk)\b",
    "worker-windows": r"\bwindows\b",
    "worker-macos": r"\b(?:macos|apple silicon)\b",
    "worker-linux": r"\blinux worker\b|\bworker linux\b",
    "security": r"\b(?:sec:|security|bezpieczeństw\w*|autoryzac\w*|cve|rustsec|passkey\w*)",
    "database": r"\b(?:sqlite|turso|libsql|duckdb|database|baz[ay] danych)\b",
    "infrastructure": r"\b(?:vps|systemd|caddy|infrastrukt\w*)\b",
    "runtime": r"\b(?:runtime|llama\.cpp)\b",
    "release": r"\b(?:release|pre-release|apk|versioncode|aktualizac\w*|wydani\w*)\b",
    "testing": r"\b(?:e2e|benchmark\w*|regresj\w*|test\w*)\b",
    "research": r"\b(?:audyt\w*|poc|ewaluac\w*|adr)\b",
    "tech-debt": r"\b(?:tech debt|dług techniczny)\b",
    "documentation": r"^(?:docs\b|documentation\b|dokumentac\w*)",
}
ALLOWED = frozenset(TITLE_RULES) | {"epic"}
PATH_RULES = {
    "ci": (".github/workflows/", ".github/actions/"),
    "documentation": ("docs/",),
    "testing": ("tests/",),
    "ui": ("web/",),
    "chess": ("web/pieces/", "elimination_chess.py", "league.py", "adjudication.py", "arbiter.py"),
    "worker": ("remote_worker_", "remote_worker_gui/"),
    "worker-android": ("remote_worker_gui/src-tauri/gen/android/", "remote_worker_gui/src-tauri/android/", "remote_worker_gui/android/", "android_"),
    "models": ("model_", "hf_candidate_", "existing_model_metadata_check.py"),
    "runtime": ("runtime_", "engine_runner.py"),
    "infrastructure": ("deploy/",),
}

def classify(title, paths=(), *, is_pr=False):
    title = title.casefold()
    labels = {name for name, pattern in TITLE_RULES.items() if re.search(pattern, title)}
    if not is_pr and re.match(r"^\s*(?:\[epic\]|epic:)(?:\s|$)", title):
        labels.add("epic")
    for path in paths:
        path = path.casefold()
        labels.update(name for name, prefixes in PATH_RULES.items() if path.startswith(prefixes))
        if path in {"readme.md", "contributing.md"}:
            labels.add("documentation")
    if labels & {"worker-android", "worker-windows", "worker-macos", "worker-linux"}:
        labels.add("worker")
    return labels & ALLOWED

def api(endpoint, *, method="GET", payload=None, paginate=False):
    args = ["gh", "api", "--method", method, endpoint]
    if paginate:
        args += ["--paginate", "--slurp"]
    if payload is not None:
        args += ["--input", "-"]
    result = subprocess.run(args, input=json.dumps(payload) if payload is not None else None,
                            capture_output=True, text=True, timeout=60, check=False)
    if result.returncode:
        # Never log untrusted response/error text or credentials.
        raise RuntimeError("GitHub API request failed")
    return json.loads(result.stdout)

def run(event, event_name, repository, request=api):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository identity")
    if event.get("action") != "opened":
        return set()
    if event.get("repository", {}).get("full_name", "").casefold() != repository.casefold():
        raise ValueError("Event repository mismatch")
    if event_name == "issues":
        item = event["issue"]
        if "pull_request" in item:
            return set()
        is_pr = False
    elif event_name == "pull_request_target":
        item = event["pull_request"]
        if item["base"]["ref"] != "main":
            return set()
        is_pr = True
    else:
        return set()
    number = item["number"]
    if type(number) is not int or number <= 0 or event.get("number", number) != number:
        raise ValueError("Invalid item number")
    root = f"repos/{repository}"
    paths = []
    if is_pr:
        pages = request(f"{root}/pulls/{number}/files?per_page=100", paginate=True)
        paths = [entry["filename"] for page in pages for entry in page]
        if len(paths) >= 3000:
            raise RuntimeError("PR file list may be truncated; manual classification required")
    labels = classify(item["title"], paths, is_pr=is_pr)
    if not labels:
        return set()
    endpoint = f"{root}/issues/{number}"
    current = {label["name"] for label in request(endpoint)["labels"]}
    missing = labels - current
    if missing:
        # POST is additive; never replace the complete label set.
        response = request(endpoint + "/labels", method="POST",
                           payload={"labels": sorted(missing)})
        if not missing <= {label["name"] for label in response}:
            raise RuntimeError("GitHub did not return all requested labels")
    return missing

HOLD, BLOCKED = "HOLD", "BLOCKED"
STATE_LABELS = frozenset({HOLD, BLOCKED})
STATE_ACTIONS = frozenset({"opened", "edited", "reopened", "closed"})
MAX_DEPENDENCIES = 20
MAX_SEARCH_RESULTS = 1000
_FENCE = re.compile(r"^\s*(?:```|~~~)")
# A marker is a whole line: optional list bullet and bold, keyword, colon.
_MARKER = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?\s*(stan etykiet|czeka na)\s*(?:\*\*|__)?\s*:"
    r"\s*(?:\*\*|__)?(.*)$", re.IGNORECASE)
_HOLD_WORDS = re.compile(r"(?<![\w-])(?:hold|no-go)(?![\w-])", re.IGNORECASE)
_BLOCKED_WORDS = re.compile(r"(?<![\w-])(?:blocked|zablokowane)(?![\w-])", re.IGNORECASE)
_GO_NO_GO = re.compile(r"(?<![\w-])go\s*/\s*no-go(?![\w-])", re.IGNORECASE)
_REFERENCE = re.compile(r"(?<![\w/&])#(\d{1,7})(?!\w)")

def state_markers(body):
    """Parse explicit state markers; returns None when the body has none.

    Only lines starting with "Stan etykiet:" or "Czeka na:" count. Lines in
    fenced code blocks and quotes (">") are ignored, as is all free text.
    """
    stan, waits, fenced = None, None, False
    for line in (body or "").splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced or line.lstrip().startswith(">"):
            continue
        match = _MARKER.match(line)
        if not match:
            continue
        keyword, value = match.group(1).casefold(), match.group(2)
        if keyword == "stan etykiet":
            stan = (stan or "") + " " + value
        else:
            waits = (waits or []) + [int(n) for n in _REFERENCE.findall(value)]
    if stan is None and waits is None:
        return None
    if stan is not None:
        stan = _GO_NO_GO.sub(" ", stan)  # "decyzja GO/NO-GO" is not a hold.
    return {
        "stan": stan is not None,
        "hold": bool(stan and _HOLD_WORDS.search(stan)),
        "blocked": bool(stan and _BLOCKED_WORDS.search(stan)),
        "waits_marker": waits is not None,
        "waits": sorted(set(waits or [])),
    }

def desired_state(markers, number, is_open):
    """Return ({label: wanted}) only for labels the markers govern."""
    if markers is None:
        return {}
    wanted = {}
    if markers["stan"]:
        wanted[HOLD] = markers["hold"]
    waits = [n for n in markers["waits"] if n != number]
    if len(waits) > MAX_DEPENDENCIES:
        raise RuntimeError("Too many dependencies in Czeka na; manual labels required")
    open_dependency = any(is_open(n) for n in waits)
    wanted[BLOCKED] = markers["blocked"] or open_dependency
    return wanted

def sync_state(root, number, body, current, request):
    """Add/remove only HOLD and BLOCKED; returns {"+HOLD", "-BLOCKED", ...}."""
    def is_open(other):
        return request(f"{root}/issues/{other}")["state"] == "open"
    wanted = desired_state(state_markers(body), number, is_open)
    endpoint = f"{root}/issues/{number}"
    add = sorted(name for name, on in wanted.items() if on and name not in current)
    remove = sorted(name for name, on in wanted.items() if not on and name in current)
    if add:
        response = request(endpoint + "/labels", method="POST", payload={"labels": add})
        if not set(add) <= {label["name"] for label in response}:
            raise RuntimeError("GitHub did not return all requested labels")
    for name in remove:
        # Fixed label names only (HOLD/BLOCKED); never replace the label set.
        request(f"{endpoint}/labels/{name}", method="DELETE")
    return {"+" + name for name in add} | {"-" + name for name in remove}

def _state_item(event, event_name, repository):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository identity")
    if event.get("action") not in STATE_ACTIONS:
        return None
    if event.get("repository", {}).get("full_name", "").casefold() != repository.casefold():
        raise ValueError("Event repository mismatch")
    if event_name == "issues":
        item = event["issue"]
        if "pull_request" in item:
            return None
    elif event_name == "pull_request_target":
        item = event["pull_request"]
        if item["base"]["ref"] != "main":
            return None
    else:
        return None
    number = item["number"]
    if type(number) is not int or number <= 0 or event.get("number", number) != number:
        raise ValueError("Invalid item number")
    return item

def run_state(event, event_name, repository, request=api):
    """Synchronize HOLD/BLOCKED for the event item, or its dependents on close."""
    item = _state_item(event, event_name, repository)
    if item is None:
        return set()
    root = f"repos/{repository}"
    number = item["number"]
    if event["action"] == "closed":
        return refresh_dependents(root, repository, number, request)
    if state_markers(item.get("body")) is None:
        return set()  # No marker: never touch manual state labels.
    # Read labels fresh; the event payload can be stale after quick edits.
    current = {label["name"] for label in request(f"{root}/issues/{number}")["labels"]}
    return {f"#{number}{change}" for change in
            sync_state(root, number, item.get("body"), current, request)}

def refresh_dependents(root, repository, closed_number, request):
    """After #N closes, recompute BLOCKED for open items whose Czeka na lists #N."""
    query = quote(f'repo:{repository} is:open in:body "Czeka na"')
    pages = request(f"search/issues?q={query}&per_page=100", paginate=True)
    if any(page.get("total_count", 0) > MAX_SEARCH_RESULTS for page in pages):
        raise RuntimeError("Too many search results; manual labels required")
    changes = set()
    for page in pages:
        for entry in page.get("items", []):
            markers = state_markers(entry.get("body"))
            if markers is None or closed_number not in markers["waits"]:
                continue
            number = entry["number"]
            if type(number) is not int or number <= 0:
                raise ValueError("Invalid item number")
            current = {label["name"] for label in entry.get("labels", [])}
            changes |= {f"#{number}{change}" for change in
                        sync_state(root, number, entry.get("body"), current, request)}
    return changes

def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    name, repository = os.environ["GITHUB_EVENT_NAME"], os.environ["GITHUB_REPOSITORY"]
    labels = run(event, name, repository)
    print("Added topic labels:", ", ".join(sorted(labels)) or "(none)")
    changes = run_state(event, name, repository)
    print("State label changes:", ", ".join(sorted(changes)) or "(none)")

if __name__ == "__main__":
    main()
