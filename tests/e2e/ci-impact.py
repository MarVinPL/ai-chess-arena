"""Conservative browser CI routing: only proven documentation-only changes skip."""
import os
import subprocess
from pathlib import PurePosixPath

def relevant(paths):
    for path in paths:
        p = PurePosixPath(path)
        # Exempt only Markdown documentation, never executable tooling/config.
        if not (p.suffix == ".md" and (path.startswith("docs/") or path in {"README.md", "CONTRIBUTING.md"})):
            return True
    return False

def preview_relevant(paths):
    # Capture on demand or UI/producer changes only, not every unrelated PR.
    exact = {"index.html", "remote_workers.html", "users.html", ".github/workflows/browser-e2e.yml", ".github/workflows/browser-e2e-v2.yml",
             "tools/visual_preview_workflows.py", "tools/visual_preview_publish_gate.py", "tools/visual_preview_github.py",
             "tests/e2e/visual-preview.cjs", "tests/e2e/visual-preview.test.cjs",
             "tests/e2e/panel-reflow.cjs", "tests/e2e/sandbox-check.cjs",
             "tests/e2e/ci-impact.py", "tests/e2e/test_ci_impact.py",
             "tools/www_visual_preview.py", "tools/visual_preview.py",
             "tools/android_release_fingerprint.py", "tools/android_release_registry.py",
             "tests/test_www_visual_preview.py", "tests/test_visual_preview.py"}
    return any(p in exact or p.startswith(("web/", "deploy/playwright-tools/")) for p in paths)


def changed(base, head):
    merge_base = subprocess.check_output(["git", "merge-base", base, head]).strip().decode("ascii")
    raw = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", merge_base, head, "--"])
    return [os.fsdecode(p) for p in raw.split(b"\0") if p]

if __name__ == "__main__":
    paths = changed(os.environ["BASE_SHA"], os.environ["HEAD_SHA"])
    run = relevant(paths)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"run={'true' if run else 'false'}", file=output)
        print(f"preview={'true' if preview_relevant(paths) else 'false'}", file=output)
    print(f"Browser impact: {'test' if run else 'documentation only / no changes'} ({len(paths)} paths)")
