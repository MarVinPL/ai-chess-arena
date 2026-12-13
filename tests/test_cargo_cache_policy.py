"""Offline B2.2 policy, collector and workflow wiring tests."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import cargo_cache_policy as policy
from scripts.cargo_cache_key import fingerprint

ROOT = Path(__file__).resolve().parents[1]
PIN = policy.PIN
SHA = "a" * 40


def identity(domain):
    data = {
        "action_sha": PIN, "domain": domain, "os": "linux", "arch": "x86_64",
        "rustc": {"version": "1.100.1", "commit": "b" * 40},
        "cargo": {"version": "1.100.1", "commit": "c" * 40},
        "target": "aarch64-linux-android", "profile": "dev",
        "lock_sha256": "d" * 64, "config_sha256": "e" * 64,
        "native": {"ndk": "27.2.12479018", "cmake": "3.22.1", "ninja": "1.12.1"},
    }

    if domain.startswith("rust-tests-"):
        data.update(target="x86_64-unknown-linux-gnu", profile="test", native=dict.fromkeys(("ndk", "cmake", "ninja")))
    return data


@pytest.mark.parametrize("platform,event,ref,domain", [
    ("android", "pull_request", "refs/pull/42/merge", "android-pr"),
    ("android", "push", "refs/heads/main", "android-main"),
    ("windows", "pull_request", "refs/pull/42/merge", "windows-pr"),
    ("windows", "push", "refs/heads/main", "windows-main"),
    ("android", "pull_request_target", "refs/heads/main", None),
    ("windows", "workflow_dispatch", "refs/heads/main", None),
    ("windows", "push", "refs/heads/feature", None),
    ("android", "pull_request", "refs/heads/main", None),
    ("android", "pull_request", "refs/pull/42/head", None),
    ("linux", "push", "refs/heads/main", None),
])
def test_worker_context(platform, event, ref, domain):
    if domain is None:
        with pytest.raises(ValueError):
            policy.worker_domain(platform, event, ref)
    else:
        assert policy.worker_domain(platform, event, ref) == domain


@pytest.mark.parametrize("domain,source,scope,budget,restore,save", [
    ("android-pr", True, False, False, True, False),
    ("android-pr", True, True, True, True, False),
    ("android-main", True, False, True, False, False),
    ("android-main", True, True, True, True, False),
    ("windows-pr", True, False, True, True, False),
    ("windows-pr", True, True, True, True, False),
    ("windows-main", True, False, True, False, False),
    ("windows-main", True, True, False, True, False),
    ("windows-main", True, True, True, True, True),
    ("trusted-release-prerelease", True, False, True, False, False),
    ("trusted-release-prerelease", True, True, True, True, False),
    ("trusted-release-latest", True, False, True, False, False),
    ("trusted-release-latest", True, True, False, True, False),
    ("trusted-release-latest", True, True, True, True, True),
    ("windows-main", False, True, True, False, False),
    ("windows-main", "true", True, True, False, False),
    ("windows-main", True, "true", True, False, False),
    ("windows-main", True, True, "true", True, False),
    ("rust-tests-pr", True, True, True, True, False),
    ("rust-tests-pr", True, False, False, True, False),
    ("rust-tests-main", True, True, True, True, True),
    ("rust-tests-main", True, False, True, False, False),
    ("rust-tests-main", True, True, False, True, False),
])
def test_policy(domain, source, scope, budget, restore, save):
    data = identity(domain)
    result = policy.decide(data, source_verified=source,
                           cache_scope_verified=scope, budget_allows_save=budget)
    assert (result["restore"], result["save"]) == (restore, save)
    assert result["prefix"] == (fingerprint(data)["restore_prefix"][:-1] if restore else "")


def test_wrong_pin_denied():
    data = dict(identity("windows-main"), action_sha="f" * 40)
    result = policy.decide(data, source_verified=True,
                           cache_scope_verified=True, budget_allows_save=True)
    assert not result["restore"] and not result["save"] and not result["prefix"]


@pytest.mark.parametrize("channel,source,pre,merged,ref,domain", [
    ("Pre-release", "b" * 40, True, False, "refs/heads/main", "trusted-release-prerelease"),
    ("Latest", SHA, False, True, "refs/heads/main", "trusted-release-latest"),
    ("Latest", "b" * 40, False, True, "refs/heads/main", None),
    ("Latest", SHA, True, False, "refs/heads/main", None),
    ("Latest", SHA, True, True, "refs/heads/main", None),
    ("Pre-release", SHA, True, True, "refs/heads/main", None),
    ("Pre-release", SHA, "true", False, "refs/heads/main", None),
    ("Pre-release", SHA, False, False, "refs/heads/main", None),
    ("Latest", SHA, False, True, "refs/heads/feature", None),
    ("Unknown", SHA, False, True, "refs/heads/main", None),
])
def test_release_provenance(channel, source, pre, merged, ref, domain):
    args = dict(event="workflow_dispatch", ref=ref, source_sha=source, workflow_sha=SHA,
                exact_pr_source_verified=pre, merged_main_source_verified=merged)
    if domain is None:
        with pytest.raises(ValueError):
            policy.release_domain(channel, **args)
    else:
        assert policy.release_domain(channel, **args) == domain


def test_release_never_inferred_from_push_main():
    with pytest.raises(ValueError):
        policy.release_domain("Latest", event="push", ref="refs/heads/main",
                              source_sha=SHA, workflow_sha=SHA,
                              exact_pr_source_verified=False, merged_main_source_verified=True)


def test_full_fingerprint_in_upstream_fallback_prefix():
    prefixes = {}
    for domain in policy.WORKER_DOMAINS:
        data = identity(domain)
        result = policy.decide(data, source_verified=True, cache_scope_verified=True)
        prefixes[domain] = result["prefix"]
        assert result["prefix"] + "-" == fingerprint(data)["restore_prefix"]
    assert len(set(prefixes.values())) == len(prefixes)
    assert not prefixes["trusted-release-latest"].startswith(prefixes["trusted-release-prerelease"])


@pytest.fixture
def worker(tmp_path):
    root = tmp_path / "repo"
    workspace = root / "remote_worker_gui/src-tauri"
    workspace.mkdir(parents=True)
    (workspace / "Cargo.toml").write_text("[package]\nname = 'fixture'\n", encoding="utf-8")
    (workspace / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
    ndk = tmp_path / "ndk"
    (ndk / "build/cmake").mkdir(parents=True)
    (ndk / "source.properties").write_text("Pkg.Revision = 27.2.12479018\n", encoding="utf-8")
    (ndk / "build/cmake/android.toolchain.cmake").touch()
    env = {
        "GITHUB_EVENT_NAME": "pull_request", "GITHUB_REF": "refs/pull/42/merge",
        "GITHUB_SHA": SHA, "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
        "CARGO_INCREMENTAL": "0", "CARGO_HOME": str(tmp_path / "cargo-home"),
        "CARGO_BUILD_JOBS": "2", "NDK_HOME": str(ndk),
    }

    def run(args, cwd):
        tool = args[0]
        if tool == "git":
            return SHA
        if tool in ("rustc", "cargo"):
            host = ("x86_64-pc-windows-msvc" if env["RUNNER_OS"] == "Windows"
                    else "x86_64-unknown-linux-gnu")
            return f"release: 1.100.1\ncommit-hash: {'b' * 40}\nhost: {host}"
        if tool == "cmake":
            return "cmake version 3.22.1\n"
        if tool == "ninja":
            return "1.12.1"
        raise AssertionError(args)

    return root, workspace, env, run


@pytest.mark.parametrize("platform", ["android", "windows"])
def test_collector_resolves_actual_inputs_and_never_grants_save(worker, platform):
    root, workspace, env, run = worker
    if platform == "windows":
        env["RUNNER_OS"] = "Windows"
    result = policy.collect_worker(platform, root, env, run)
    assert result["domain"] == platform + "-pr"
    assert result["restore"] and not result["save"]
    assert result["prefix"].startswith("arena-cargo-v1-")
    (workspace / "Cargo.lock").write_text("version = 4\n# changed\n")
    changed = policy.collect_worker(platform, root, env, run)
    assert changed["prefix"] != result["prefix"]
    (workspace / "Cargo.toml").write_text("[package]\nname = 'changed'\n")
    assert policy.collect_worker(platform, root, env, run)["prefix"] != changed["prefix"]


@pytest.mark.parametrize("platform", ["android", "windows"])
def test_main_stays_cold_without_scope_proof(worker, platform):
    root, _, env, run = worker
    env.update(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main")
    if platform == "windows":
        env["RUNNER_OS"] = "Windows"
    result = policy.collect_worker(platform, root, env, run)
    assert result["domain"] == platform + "-main"
    assert not result["restore"] and not result["save"] and not result["prefix"]


@pytest.mark.parametrize("change", [
    {"CARGO_INCREMENTAL": "1"},
    {"CARGO_BUILD_JOBS": "bad"},
    {"CARGO_REGISTRIES_PRIVATE_TOKEN": "synthetic-not-a-secret"},
    {"RUSTFLAGS": "-C opt-level=3"},
    {"GITHUB_SHA": "b" * 40},
    {"GITHUB_EVENT_NAME": "pull_request_target"},
    {"RUNNER_ARCH": "ARM64"},
    {"NDK_HOME": ""},
    {"CARGO_HOME": "relative"},
])
def test_bad_context_cold_build(worker, change):
    root, _, env, run = worker
    env.update(change)
    assert policy.workflow_outputs("android", root, env, run) == {
        "domain": "", "prefix": "", "restore": False, "save": False}


@pytest.mark.parametrize("location", ["workspace", "cargo-home"])
def test_unknown_config_never_hashed(worker, location):
    root, workspace, env, run = worker
    path = (workspace / ".cargo" if location == "workspace" else Path(env["CARGO_HOME"]))
    path.mkdir()
    (path / "config.toml").write_text("# unqualified synthetic config")
    assert not policy.workflow_outputs("android", root, env, run)["restore"]


def test_missing_native_and_toolchain_cold_build(worker):
    root, _, env, run = worker
    props = Path(env["NDK_HOME"]) / "source.properties"
    props.write_text("Pkg.Revision = 1.0.0\n")
    assert not policy.workflow_outputs("android", root, env, run)["restore"]
    props.write_text("Pkg.Revision = 27.2.12479018\n")

    def bad_run(args, cwd):
        return "release: stable" if args[0] == "rustc" else run(args, cwd)

    assert not policy.workflow_outputs("android", root, env, bad_run)["restore"]


@pytest.mark.parametrize("file,job,platform", [
    ("android-worker-apk.yml", "apk", "android"),
    ("worker-multiplatform.yml", "windows", "windows"),
    ("worker-android-trusted-release.yml", "build", "release"),
])
def test_workflow_policy(file, job, platform):
    doc = yaml.load((ROOT / ".github/workflows" / file).read_text(), Loader=yaml.BaseLoader)
    job = doc["jobs"][job]
    assert job["env"]["CARGO_INCREMENTAL"] == "0"
    steps = job["steps"]
    actions = [step for step in steps if step.get("uses", "").startswith("swatinem/rust-cache@")]
    assert len(actions) == 1
    action = actions[0]
    assert action["uses"] == "swatinem/rust-cache@" + PIN
    inputs = action["with"]
    assert inputs["cache-provider"] == "github"
    assert inputs["cache-bin"] == inputs["cache-on-failure"] == "false"
    assert inputs["cache-targets"] == ("true" if platform == "windows" else "false")
    assert "shared-key" not in inputs and "key" not in inputs
    if platform == "release":
        assert action["if"] == "${{ false }}"
        assert inputs["save-if"] == "false"
        assert inputs["prefix-key"] == "arena-cargo-v1-hold-unqualified-release"
        return
    collector = next(step for step in steps if step.get("id") == "cargo-cache")
    assert steps.index(collector) < steps.index(action)
    assert collector["working-directory"] == "."
    assert "continue-on-error" not in collector
    assert collector["run"].endswith("scripts/cargo_cache_policy.py " + platform)
    assert inputs["prefix-key"] == "${{ steps.cargo-cache.outputs.prefix }}"
    assert action["if"] == "steps.cargo-cache.outputs.restore == 'true' && steps.cargo-cache.outputs.prefix != ''"
    if platform == "android":
        assert inputs["save-if"] == "false"
    else:
        assert job["permissions"] == {"contents": "read", "actions": "read"}
        assert collector["env"] == {"GITHUB_TOKEN": "${{ github.token }}"}
        assert inputs["save-if"] == "${{ github.event_name == 'push' && github.ref == 'refs/heads/main' && steps.cargo-cache.outputs.save == 'true' }}"
        assert 'git show "HEAD:scripts/$helper"' in steps[0]["run"]

def test_cli_cold_build_is_successful_and_emits_only_policy_outputs(tmp_path):
    output = tmp_path / "github-output"
    env = dict(os.environ, GITHUB_EVENT_NAME="pull_request_target",
               GITHUB_REF="refs/heads/main", GITHUB_OUTPUT=str(output))
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/cargo_cache_policy.py"), "android"],
        cwd=ROOT, env=env, text=True, capture_output=True, check=True,
    )
    assert result.stderr == ""
    assert result.stdout == "Cargo cache skipped: identity or policy not qualified.\n"
    assert output.read_text().splitlines() == ["prefix=", "restore=false", "save=false"]


def test_rust_tests_collector_hold(worker):
    root, _, env, run = worker
    env["CARGO_PROFILE_TEST_DEBUG"] = "0"
    result = policy.collect_worker("rust-tests", root, env, run)
    assert result["domain"] == "rust-tests-pr"
    assert result["restore"] and not result["save"]
    env.update(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main")
    result = policy.collect_worker("rust-tests", root, env, run)
    assert result["domain"] == "rust-tests-main"
    assert not result["restore"] and not result["save"]
    env["GITHUB_REF"] = "refs/heads/feature"
    assert not policy.workflow_outputs("rust-tests", root, env, run)["restore"]


def test_rust_tests_workflow_hold():
    doc = yaml.load((ROOT / ".github/workflows/worker-rust-tests.yml").read_text(), Loader=yaml.BaseLoader)
    job = doc["jobs"]["rust-unit-tests"]
    assert job["env"]["CARGO_PROFILE_TEST_DEBUG"] == job["env"]["CARGO_INCREMENTAL"] == "0"
    steps = job["steps"]
    collector = next(s for s in steps if s.get("id") == "cargo-cache")
    action = next(s for s in steps if s.get("uses", "").startswith("swatinem/rust-cache@"))
    assert collector["run"].endswith("cargo_cache_policy.py rust-tests")
    assert steps.index(collector) < steps.index(action)
    assert action["uses"] == "swatinem/rust-cache@" + PIN
    assert action["with"]["cache-targets"] == action["with"]["cache-bin"] == action["with"]["cache-on-failure"] == "false"
    assert action["with"]["save-if"] == "${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' && steps.cargo-cache.outputs.save == 'true' }}"


def test_windows_main_authorizes_restore_and_save_under_budget(worker):
    root, _, env, run = worker
    env.update(
        RUNNER_OS="Windows",
        GITHUB_EVENT_NAME="push",
        GITHUB_REF="refs/heads/main",
        GITHUB_REF_NAME="main",
        GITHUB_REPOSITORY="MarVinPL/ai-chess-arena",
    )
    allowed = policy.collect_worker("windows", root, env, run, budget_checker=lambda _: True)
    assert allowed["domain"] == "windows-main"
    assert allowed["restore"] is True and allowed["save"] is True
    assert allowed["prefix"].startswith("arena-cargo-v1-")

    blocked = policy.collect_worker("windows", root, env, run, budget_checker=lambda _: False)
    assert blocked["domain"] == "windows-main"
    assert blocked["restore"] is True and blocked["save"] is False
    assert blocked["prefix"] == allowed["prefix"]


def test_windows_pr_restores_main_prefix_readonly(worker):
    root, _, env, run = worker
    env.update(
        RUNNER_OS="Windows",
        GITHUB_REPOSITORY="MarVinPL/ai-chess-arena",
    )
    pr_result = policy.collect_worker("windows", root, env, run, budget_checker=lambda _: True)
    assert pr_result["domain"] == "windows-pr"
    assert pr_result["restore"] is True and pr_result["save"] is False

    env.update(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main", GITHUB_REF_NAME="main")
    main_result = policy.collect_worker("windows", root, env, run, budget_checker=lambda _: True)
    assert pr_result["prefix"] == main_result["prefix"]


def test_check_github_cache_budget_fail_closed():
    import io, json as _json

    class FakeResp:
        def __init__(self, payload, status=200):
            self._data = _json.dumps(payload).encode("utf-8")
            self.status = status
        def read(self):
            return self._data
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    base_env = {"GITHUB_TOKEN": "tok", "GITHUB_REPOSITORY": "MarVinPL/ai-chess-arena"}
    assert policy.check_github_cache_budget(
        base_env, urlopen=lambda req, timeout=5: FakeResp({"active_caches_size_in_bytes": 3_000_000_000})
    ) is True
    assert policy.check_github_cache_budget(
        base_env, urlopen=lambda req, timeout=5: FakeResp({"active_caches_size_in_bytes": 8_500_000_000})
    ) is False
    assert policy.check_github_cache_budget(
        base_env, urlopen=lambda req, timeout=5: FakeResp({"active_caches_size_in_bytes": True})
    ) is False
    assert policy.check_github_cache_budget(
        base_env, urlopen=lambda req, timeout=5: (_ for _ in ()).throw(OSError("offline"))
    ) is False
    assert policy.check_github_cache_budget({"GITHUB_REPOSITORY": "MarVinPL/ai-chess-arena"}) is False
    assert policy.check_github_cache_budget({"GITHUB_TOKEN": "tok", "GITHUB_REPOSITORY": "../bad"}) is False
