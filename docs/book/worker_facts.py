"""Conservative source-level facts, not a general YAML/Rust interpreter."""
import re

WORKFLOW = ".github/workflows/worker-multiplatform.yml"
NATIVE = "remote_worker_gui/src-tauri/src/android_native_executor.rs"

# The supported syntax is deliberately limited to the reviewed block-mapping
# layout and exact job-level expressions. Never evaluate arbitrary expressions.
JOB_NAMES = {"detect", "linux", "windows", "android", "android_main", "prune", "macos"}
JOB_KEYS = {"name", "needs", "if", "runs-on", "timeout-minutes", "defaults",
            "steps", "uses", "permissions", "with", "concurrency", "outputs",
            "strategy", "env", "continue-on-error", "container", "services",
            "environment", "secrets"}
TOP_KEYS = {"name", "on", "permissions", "concurrency", "jobs", "run-name", "env", "defaults"}

def job_conditions(source):
    """Recognize only the canonical workflow layout; reject ambiguous mappings."""
    if "\t" in source or "\r" in source:
        raise ValueError("Unsupported worker workflow whitespace")
    jobs = {}
    top = set()
    section = current = None
    property_is_block = False
    for line in source.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            match = re.fullmatch(r"([a-z][a-z-]*):(?: .*)?", line)
            if not match or match[1] not in TOP_KEYS or match[1] in top:
                raise ValueError("Unsupported or duplicate workflow top-level key")
            section = match[1]
            top.add(section)
            current = None
            if section == "jobs" and line != "jobs:":
                raise ValueError("Expected canonical jobs mapping")
        elif section == "jobs" and indent == 2:
            match = re.fullmatch(r"  ([a-z][a-z_]*):", line)
            if not match or match[1] not in JOB_NAMES or match[1] in jobs:
                raise ValueError("Unsupported or duplicate Worker job")
            current = match[1]
            jobs[current] = {}
            property_is_block = False
        elif section == "jobs" and indent == 4:
            match = re.fullmatch(r"    ([a-z][a-z-]*):(?: (.*))?", line)
            if not match or current is None or match[1] not in JOB_KEYS or match[1] in jobs[current]:
                raise ValueError("Unsupported or duplicate Worker job property")
            value = match[2] or ""
            if value.startswith(("&", "*", "!", "{", ">", "|")):
                raise ValueError("Unsupported Worker job property syntax")
            jobs[current][match[1]] = value
            property_is_block = not value
        elif section == "jobs" and (indent < 6 or current is None or not property_is_block):
            raise ValueError("Unsupported Worker job indentation")
    if "jobs" not in top or not {"detect", "linux", "windows", "android", "android_main", "prune"} <= jobs.keys():
        raise ValueError("Missing reviewed Worker jobs")
    # A new macOS job needs an explicit reviewed policy, not an inferred status.
    if "macos" in jobs:
        raise ValueError("macOS job requires reviewed documentation mapping")
    return jobs

def condition(job, platform, expected):
    value = job.get("if", "")
    if value.startswith("${{ ") and value.endswith(" }}"):
        value = value[4:-3].strip()
    if value == expected or value == "false && " + expected:
        return "Blokada literalna false" if value.startswith("false && ") else "Warunkowa selekcja"
    raise ValueError("Unsupported CI condition for " + platform)

def gate_rows(source):
    jobs = job_conditions(source)
    rows = []
    for platform, label in (("linux", "Linux"), ("windows", "Windows")):
        simple = "needs.detect.outputs." + platform + " == 'true'"
        guarded = "needs.detect.outputs.worker_source == 'true' && " + simple
        value = jobs[platform].get("if", "")
        if value.startswith("${{ ") and value.endswith(" }}"):
            value = value[4:-3].strip()
        expected = guarded if value in (guarded, "false && " + guarded) else simple
        rows.append((label, condition(jobs[platform], platform, expected)))
    expected = "needs.detect.outputs.worker_source == 'true' && needs.detect.outputs.android == 'true'"
    rows.append(("Android — PR", condition(jobs["android"], "android", expected + " && github.event_name == 'pull_request'")))
    automatic = expected + " && github.event_name == 'push' && github.ref == 'refs/heads/main'"
    manual = expected + " && (github.event_name == 'push' || github.event_name == 'workflow_dispatch') && github.ref == 'refs/heads/main'"
    value = jobs["android_main"].get("if", "")
    if value.startswith("${{ ") and value.endswith(" }}"):
        value = value[4:-3].strip()
    selected = manual if value in (manual, "false && " + manual) else automatic
    state = condition(jobs["android_main"], "android_main", selected)
    if selected == manual and not value.startswith("false && "):
        state += " (push / ręczna kwalifikacja)"
    rows.append(("Android — main", state))
    rows.append(("macOS Apple Silicon", "Brak osobnego joba w tym workflow"))
    return rows

def native_dispatch(source):
    # The identifier is also used in code; only the single declaration is
    # supported. Reject attributes immediately above it, comments/strings
    # masquerading as declarations and non-literal initializers.
    lines = source.splitlines()
    declarations = [(i, line) for i, line in enumerate(lines)
                    if re.search(r"\b(?:const|static)\s+NATIVE_DISPATCH_ENABLED\b", line)]
    if len(declarations) != 1:
        raise ValueError("Expected one native dispatch declaration")
    i, line = declarations[0]
    match = re.fullmatch(r"pub\(crate\) const NATIVE_DISPATCH_ENABLED: bool = (true|false);", line)
    # This file's gate is an unconditionally declared top-level constant in
    # the simple header before the first item. Reject unfamiliar header syntax.
    header = lines[:i]
    if not match or any(not (not l.strip() or l.startswith("//") or
                             re.fullmatch(r"use [A-Za-z0-9_:, {}]+;", l)) for l in header):
        raise ValueError("Unsupported native dispatch declaration")
    return match[1]

def fragment(workflow, native):
    table = "| Job / platforma | Bramka w kodzie |\n| --- | --- |\n"
    table += "\n".join(f"| {name} | {state} |" for name, state in gate_rows(workflow))
    return table + "\n\nStała źródłowa `NATIVE_DISPATCH_ENABLED`: **" + native_dispatch(native) + "**."
