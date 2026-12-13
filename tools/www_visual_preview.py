"""WWW producer for Visual Preview v1. Capture-only; no build/deploy authorization.

GitHub supplies read-only run/job identity outside the screenshot staging area.
The capture process receives a fresh HOME and only the environment it needs.
The resulting receipt is CI evidence, not an attestation of arbitrary PR code.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools import visual_preview as vp
from tools.android_release_fingerprint import canonical_digest, valid_hex

from tools import visual_preview_workflows as wf

WORKFLOW = wf.SUCCESSOR_PATH
JOB = "Browser E2E"
SCENARIOS = ("live", "tournaments", "models", "history", "settings", "workers")
SIZES = ((1348, 926), (390, 844))
INPUTS = (
    "index.html", "remote_workers.html", "web",
    "deploy/playwright-tools", "tests/e2e/visual-preview.cjs",
    "tests/e2e/panel-reflow.cjs", "tests/e2e/sandbox-check.cjs",
    "tests/e2e/ci-impact.py", WORKFLOW, "tools/www_visual_preview.py",
    "tools/visual_preview.py", "tools/android_release_fingerprint.py",
    "tools/android_release_registry.py", "tools/visual_preview_workflows.py",
    "tools/visual_preview_publish_gate.py", "tools/visual_preview_github.py",
    "tools/visual_preview_gallery.py", "tools/visual_preview_retention.py",
)


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def snapshot(root, sha):
    """Fingerprint actual tracked UI/capture inputs, not a manifest claim."""
    root = Path(root)
    vp.require(valid_hex(sha, vp.SHA)
               and git(root, "rev-parse", "HEAD").decode().strip() == sha,
               "checkout SHA differs")
    listing = git(root, "ls-tree", "-r", "-z", sha, "--", *INPUTS)
    files = {}
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        header, name = entry.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split()
        rel = name.decode("utf-8")
        vp.require(mode in ("100644", "100755") and kind == "blob",
                   "unsupported tracked preview input")
        path = root / rel
        vp.require(path.is_relative_to(root) and all(not p.is_symlink()
                   for p in (path, *path.parents) if p != root.parent),
                   "unsafe preview input path")
        vp.require(stat.S_ISREG(path.stat().st_mode), "nonregular preview input")
        data = path.read_bytes()
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        vp.require(blob == oid, "preview input differs from checkout: " + rel)
        files[rel] = hashlib.sha256(data).hexdigest()
    vp.require(all(p in files or any(k.startswith(p + "/") for k in files)
                   for p in INPUTS), "missing preview input group")
    return canonical_digest({"schema": 1, "source_sha": sha, "files": files})


def positive_env(env, key):
    value = env.get(key, "")
    vp.require(re.fullmatch(r"[1-9][0-9]{0,18}", value) is not None, "invalid " + key)
    number = int(value)
    vp.require(vp.positive(number), "invalid " + key)
    return number


def identity(env, event, run, jobs):
    """Bind the same-repository CI event, exact attempt and unique hosted job."""
    sha = env.get("PREVIEW_HEAD_SHA")
    workflow_sha = env.get("GITHUB_WORKFLOW_SHA")
    event_name = env.get("GITHUB_EVENT_NAME")
    run_id = positive_env(env, "GITHUB_RUN_ID")
    attempt = positive_env(env, "GITHUB_RUN_ATTEMPT")
    vp.require(env.get("GITHUB_REPOSITORY") == vp.REPOSITORY
               and env.get("GITHUB_JOB") == "browser-e2e"
               and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
               and env.get("RUNNER_OS") == "Linux"
               and env.get("GITHUB_WORKFLOW_REF", "").startswith(vp.REPOSITORY + "/" + WORKFLOW + "@")
               and valid_hex(sha, vp.SHA) and valid_hex(workflow_sha, vp.SHA),
               "invalid hosted workflow identity")
    pr = None
    successor_id = wf.env_successor(env)
    vp.require(event_name == "workflow_dispatch" and attempt == 1
               and env.get("GITHUB_REF") == "refs/heads/main"
               and env.get("GITHUB_SHA") == sha == workflow_sha
               and env.get("GITHUB_WORKFLOW_REF") == vp.REPOSITORY+"/"+WORKFLOW+"@refs/heads/main",
               "only first-attempt protected-main successor capture is supported")
    vp.require(run.get("id") == run_id and run.get("run_attempt") == attempt
               and run.get("head_sha") == sha and run.get("event") == event_name
               and run.get("path") == WORKFLOW and run.get("workflow_id") == successor_id
               and run.get("repository", {}).get("full_name") == vp.REPOSITORY,
               "GitHub run identity differs")
    items = jobs.get("jobs")
    vp.require(type(items) is list and jobs.get("total_count") == len(items),
               "incomplete job inventory")
    candidates = [j for j in items if j.get("name") == JOB]
    vp.require(len(candidates) == 1, "missing or ambiguous browser job")
    job = candidates[0]
    vp.require(job.get("run_id") == run_id and job.get("run_attempt") == attempt
               and job.get("head_sha") == sha and vp.positive(job.get("id"))
               and job.get("status") == "in_progress"
               and job.get("labels") == ["ubuntu-24.04"]
               and job.get("runner_group_name") == "GitHub Actions",
               "GitHub browser job differs")
    image_os, image_version = env.get("ImageOS", ""), env.get("ImageVersion", "")
    vp.require(image_os and image_version and image_os.lower() != "unknown"
               and image_version.lower() != "unknown", "runner image unavailable")
    return dict(repository=vp.REPOSITORY, platform="www", source_sha=sha,
                version="git-" + sha[:12], run_id=run_id, run_attempt=attempt,
                job_id=job["id"], pr=pr, runner="github-hosted-standard",
                runner_image=image_os + "-" + image_version, runtime="chromium",
                data_profile="synthetic-offline"), workflow_sha


def expected_images():
    return [(scenario, width, height, vp.png_name(scenario, "dark", width, height))
            for width, height in SIZES for scenario in SCENARIOS]


def read_json(path, limit=1024 * 1024):
    _, _, raw = vp.read_regular(path, limit, collect=True)
    return vp.load_manifest(raw) if limit <= vp.MAX_MANIFEST else json.loads(raw)


def assemble(raw, bundle, capture, source, now):
    """Validate all twelve original Chromium PNGs, then package only approved files."""
    raw, bundle = Path(raw), Path(bundle)
    images = expected_images()
    vp.require(set(os.listdir(raw)) == {i[3] for i in images} | {"runtime.json"},
               "capture is incomplete or contains extra files")
    vp.require(read_json(raw / "runtime.json", 1024) == {"version": capture["runtime_version"]},
               "runtime evidence differs")
    bundle.mkdir(mode=0o700)
    entries = []
    for scenario, width, height, name in images:
        size, digest, data = vp.read_regular(raw / name, vp.MAX_PNG, collect=True)
        vp.require(vp.png_dimensions(data) == (width, height), "PNG dimensions differ")
        (bundle / name).write_bytes(data)
        entries.append(dict(scenario=scenario, theme="dark", width=width, height=height,
                            path=name, size=size, sha256=digest))
    created = vp.strict_time(capture["created_at"])
    manifest = dict(schema=1, status="captured", source=source, capture=capture,
                    artifact_name=vp.artifact_name(capture), created_at=capture["created_at"],
                    expires_at=(created + timedelta(days=vp.RETENTION_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    retention_days=vp.RETENTION_DAYS, images=entries)
    data = (json.dumps(manifest, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    (bundle / "manifest.json").write_bytes(data)
    _, sums = vp.validate_manifest(bundle, capture=capture, source=source, now=now)
    # SHA256SUMS is added only after the strict capture-stage directory validator.
    (bundle / "SHA256SUMS").write_text(sums, encoding="utf-8")
    return manifest["artifact_name"], hashlib.sha256(data).hexdigest()


def produce(root, metadata, output, env):
    root, metadata, output = Path(root), Path(metadata), Path(output)
    vp.require(not output.exists() and not output.is_symlink(), "preview output already exists")
    capture, workflow_sha = identity(
        env, read_json(Path(env["GITHUB_EVENT_PATH"])),
        read_json(metadata / "run.json"), read_json(metadata / "jobs.json"))
    sha = capture["source_sha"]
    before = snapshot(root, sha)
    vp.require(env.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") == shutil.which("google-chrome"),
               "unexpected browser executable")
    vp.require(Path(env.get("PLAYWRIGHT_TOOLS_HOME", "")).resolve()
               == (root / "deploy/playwright-tools").resolve(), "unexpected Playwright tools")
    with tempfile.TemporaryDirectory(prefix="www-preview-", dir=output.parent) as tmp:
        tmp = Path(tmp)
        raw, home, bundle = tmp / "raw", tmp / "home", tmp / "bundle"
        raw.mkdir(mode=0o700)
        home.mkdir(mode=0o700)
        safe_env = {"PATH": env["PATH"], "HOME": str(home), "TMPDIR": str(tmp),
                    "LANG": "C.UTF-8", "TZ": "UTC",
                    "PLAYWRIGHT_TOOLS_HOME": str(root / "deploy/playwright-tools"),
                    "PLAYWRIGHT_CHROMIUM_EXECUTABLE": env["PLAYWRIGHT_CHROMIUM_EXECUTABLE"]}
        capture["created_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        subprocess.run(["sh", "deploy/playwright-tools/run", "tests/e2e/visual-preview.cjs", str(raw)],
                       cwd=root, env=safe_env, check=True, timeout=180)
        vp.require(snapshot(root, sha) == before, "preview inputs changed during capture")
        runtime = read_json(raw / "runtime.json", 1024)
        vp.require(runtime.keys() == {"version"}
                   and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", runtime["version"]),
                   "invalid Chromium version")
        capture["runtime_version"] = runtime["version"]
        source = dict.fromkeys(vp.SOURCE_FIELDS)
        source.update({k: capture[k] for k in ("repository", "platform", "source_sha",
                                                "version", "run_id", "run_attempt", "job_id", "pr")})
        source.update(kind="web-checkout", build_sha=sha, workflow_sha=workflow_sha,
                      input_sha256=canonical_digest({"checkout": before, "runner_image": capture["runner_image"],
                                                      "chromium": capture["runtime_version"]}))
        name, digest = assemble(raw, bundle, capture, source, datetime.now(timezone.utc))
        # Same filesystem, private temp directory; never expose a partial bundle.
        bundle.rename(output)
    return name, digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    name, digest = produce(root, args.metadata, args.output, os.environ)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        print(f"artifact_name={name}\nmanifest_sha256={digest}", file=stream)
    print(f"Visual Preview WWW: 12/12 PNG; manifest SHA-256 {digest}")


if __name__ == "__main__":
    main()
