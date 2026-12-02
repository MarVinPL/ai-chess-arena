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

def changed(base, head):
    merge_base = subprocess.check_output(["git", "merge-base", base, head]).strip().decode("ascii")
    raw = subprocess.check_output(["git", "diff", "--no-renames", "--name-only", "-z", merge_base, head, "--"])
    return [os.fsdecode(p) for p in raw.split(b"\0") if p]

if __name__ == "__main__":
    paths = changed(os.environ["BASE_SHA"], os.environ["HEAD_SHA"])
    run = relevant(paths)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"run={'true' if run else 'false'}", file=output)
    print(f"Browser impact: {'test' if run else 'documentation only / no changes'} ({len(paths)} paths)")
