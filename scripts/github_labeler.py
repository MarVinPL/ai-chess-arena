"""Conservative, additive labels for new Issues and PRs; no PR-head code."""
import json
import os
import re
import subprocess
from pathlib import Path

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

def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    labels = run(event, os.environ["GITHUB_EVENT_NAME"], os.environ["GITHUB_REPOSITORY"])
    print("Added topic labels:", ", ".join(sorted(labels)) or "(none)")

if __name__ == "__main__":
    main()
