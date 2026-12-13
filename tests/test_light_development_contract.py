"""Offline-only fixtures: no subprocess, filesystem probes or actual tools."""
from dataclasses import replace
import pytest

from tools import light_development_contract as c

BOOT = "11111111-1111-1111-1111-111111111111"
ROOT_UUID = "22222222-2222-2222-2222-222222222222"
DATA_UUID = "33333333-3333-3333-3333-333333333333"
NOW = 1000 * 10**9
GIB = c.GIB
MIB = c.MIB
ROOT_RESERVE_BYTES = 10_000_000_000


def fixture(operation=c.Operation.RUST_VERSION):
    p = c.make_plan("pilot-1", "a" * 40, "b" * 64, "c" * 64,
                    operation, "d" * 64)
    root = c.MountIdentity("/", ROOT_UUID, (8, 1), 1, "ext4", "/", True)
    data = c.MountIdentity("/data", DATA_UUID, (8, 17), 2, "ext4", "/", True)

    def path(name, inode, kind="directory"):
        return c.PathIdentity(name, name, data.device, data.mount_id, inode,
                              1000, 1000, 0o775, "e" * 64,
                              None if kind == "directory" else "d" * 64, kind)

    e = c.Expected(p.binding_sha256, BOOT, root, data,
                   path(c.SDK, 11), path(c.RUSTUP, 12),
                   path(p.argv[0], 13, "executable"),
                   1901, 1901, 350_000, 350_000, MIB, 32, 5*MIB, 32)
    s = c.Snapshot(
        p.binding_sha256, BOOT, root, data, e.sdk, e.rustup, e.executable,
        ROOT_RESERVE_BYTES + MIB, 6*GIB + 5*MIB, 350_032, 350_032,
        2, 2560*MIB, 2*GIB, 1000, 1000, 1000, 1000, 1000, 1000,
        NOW, NOW-10**9, NOW+300*10**9, True, True, True, True, True, True)
    return p, e, s


def sandbox(p, e):
    return c.SandboxFacts(
        binding_sha256=p.binding_sha256, boot_id=e.boot_id,
        uid=e.executor_uid, gid=e.executor_gid, expected_identity=True,
        no_admin_or_sudo=True, no_capabilities=True, no_new_privileges=True,
        private_mount_namespace=True, toolchain_ro=True,
        only_private_scratch_writable=True, unrelated_paths_hidden=True,
        network_isolated=True, host_sockets_hidden=True,
        no_delegation_or_restart=True, output_and_io_bounded=True,
        one_task_exclusive=True, cpu_quota_percent=25, memory_max_bytes=256*MIB,
        swap_max_bytes=0, tasks_max=32, scratch_bytes=64*MIB,
        scratch_inodes=4096, total_seconds=300, execution_seconds=270,
        stop_seconds=30)


def completion(p, e):
    return c.CompletionFacts(
        binding_sha256=p.binding_sha256, boot_id=e.boot_id,
        elapsed_seconds=300, max_poll_gap_seconds=5, exit_code=0,
        stop_confirmed=True, no_writers=True, controls_intact=True,
        output_verified=True, output_truncated=False, scratch_removed=True,
        inputs_unchanged=True, evidence_verified=True,
        evidence_verified_before_cleanup=True,
        evidence_bytes=4*MIB, evidence_files=16, retention_days=90)


def rejected(r):
    assert not r.source_checks_pass and r.reasons
    assert r.execution_authorized is False


@pytest.mark.parametrize("op", list(c.Operation))
def test_exact_operation_and_limits(op):
    p, e, s = fixture(op)
    assert c.review_preflight(p, e, s, NOW).source_checks_pass
    assert not c.review_preflight(p, e, s, NOW).execution_authorized
    assert p.argv[0].startswith((c.SDK+"/", c.RUSTUP+"/"))
    env = dict(p.environment)
    assert env["ANDROID_HOME"] == env["ANDROID_SDK_ROOT"] == c.SDK
    assert env["RUSTUP_HOME"] == c.RUSTUP
    assert env["RUSTUP_TOOLCHAIN"] == c.TOOLCHAIN
    assert env["HOME"] == "/scratch/home"
    assert env["CARGO_NET_OFFLINE"] == "true"
    assert "LD_PRELOAD" not in env and "SSH_AUTH_SOCK" not in env
    assert p.cwd == "/scratch"
    assert p == c.make_plan(p.task_id, p.source_sha, p.policy_sha256,
                            p.inventory_sha256, op, p.executable_sha256)


@pytest.mark.parametrize("op", ["rust-version", "cargo build", "adb shell",
                               "sdkmanager", "gradle", "bash", None, 1])
def test_unenumerated_commands_refused(op):
    with pytest.raises(c.ContractError):
        c.make_plan("pilot-1", "a"*40, "b"*64, "c"*64, op, "d"*64)


@pytest.mark.parametrize("key,value", [
    ("task_id", "../x"), ("task_id", "x"*65), ("task_id", None),
    ("source_sha", "a"*39), ("policy_sha256", "z"*64),
    ("inventory_sha256", None), ("executable_sha256", "d"*63)])
def test_bad_plan_input(key, value):
    p, _, _ = fixture()
    kwargs = {k: getattr(p, k) for k in ("task_id", "source_sha", "policy_sha256",
                                       "inventory_sha256", "operation", "executable_sha256")}
    kwargs[key] = value
    with pytest.raises(c.ContractError):
        c.make_plan(**kwargs)


@pytest.mark.parametrize("delta", [
    {"argv": ("/bin/sh", "-c", "anything")},
    {"cwd": "/home/debian"},
    {"environment": (("LD_PRELOAD", "/tmp/bad"),)},
    {"binding_sha256": "f"*64},
    {"operation": "rust-version"},
])
def test_plan_tampering(delta):
    p, e, s = fixture()
    rejected(c.review_preflight(replace(p, **delta), e, s, NOW))


@pytest.mark.parametrize("delta", [
    {"binding_sha256": "f"*64}, {"boot_id": DATA_UUID},
    {"data_free_bytes": 6*GIB+5*MIB-1},
    {"root_free_inodes": 350_031}, {"data_free_inodes": 350_031},
    {"cpus": 1}, {"available_ram_bytes": 2560*MIB-1},
    {"free_swap_bytes": 2*GIB-1}, {"load1_milli": 1001},
    {"psi_cpu_some": 1001}, {"psi_memory_some": 1001},
    {"psi_memory_full": 1001}, {"psi_io_some": 1001}, {"psi_io_full": 1001},
    {"observed_ns": NOW-5*10**9-1}, {"observed_ns": NOW+1},
    {"backup_observed_ns": NOW-300*10**9-1},
    {"backup_clear_until_ns": NOW+300*10**9-1},
    {"backup_clear": False}, {"consumers_clear": None},
    {"services_healthy": 1}, {"no_nested_mounts_or_aliases": False},
    {"inputs_requalified": False}, {"growth_budget_bounded": None},
    {"root_free_bytes": True}, {"load1_milli": float("nan")},
    {"psi_io_some": -1},
])
def test_preflight_refusals(delta):
    p, e, s = fixture()
    rejected(c.review_preflight(p, e, replace(s, **delta), NOW))


@pytest.mark.parametrize(("remaining_bytes", "expected_reasons"), [
    (ROOT_RESERVE_BYTES - 1, ("root-reserve",)),
    (ROOT_RESERVE_BYTES, ()),
    (ROOT_RESERVE_BYTES + 1, ()),
])
def test_root_reserve_after_planned_growth(remaining_bytes, expected_reasons):
    p, e, s = fixture()
    observation = replace(s, root_free_bytes=remaining_bytes + e.root_growth_bytes)

    result = c.review_preflight(p, e, observation, NOW)

    assert result.reasons == expected_reasons
    assert result.source_checks_pass is (not expected_reasons)
    assert result.execution_authorized is False


@pytest.mark.parametrize("delta", [
    {"uuid": ROOT_UUID}, {"device": (8, 1)}, {"mount_id": 1},
    {"fs_type": "tmpfs"}, {"target": "/"}, {"fs_root": "/subdir"},
    {"host_rw": False}, {"mount_id": True}, {"uuid": None},
])
def test_mount_identity(delta):
    p, e, s = fixture()
    rejected(c.review_preflight(p, e, replace(s, data=replace(s.data, **delta)), NOW))


@pytest.mark.parametrize("delta", [
    {"realpath": "/home/debian/android-sdk"}, {"mount_id": 4},
    {"device": (8, 1)}, {"inode": 99}, {"uid": 0}, {"gid": 0},
    {"mode": 0o777}, {"acl_sha256": "f"*64}, {"kind": "symlink"},
])
def test_path_identity(delta):
    p, e, s = fixture()
    rejected(c.review_preflight(p, e, replace(s, sdk=replace(s.sdk, **delta)), NOW))


def test_executable_digest_mismatch_even_when_snapshots_agree():
    p, e, s = fixture()
    bad = replace(e.executable, content_sha256="f"*64)
    rejected(c.review_preflight(p, replace(e, executable=bad),
                               replace(s, executable=bad), NOW))


@pytest.mark.parametrize("delta", [
    {"root_inode_floor": 199999}, {"data_inode_floor": 199999},
    {"root_growth_bytes": 0}, {"root_growth_inodes": 0},
    {"data_growth_bytes": 4*MIB-1}, {"data_growth_inodes": 15},
    {"root_growth_bytes": -1}, {"binding_sha256": "f"*64},
    {"executor_uid": 0}, {"executor_gid": True},
])
def test_expected_policy_refusal(delta):
    p, e, s = fixture()
    rejected(c.review_preflight(p, replace(e, **delta), s, NOW))


def test_sandbox_positive_never_authorizes():
    p, e, _ = fixture()
    r = c.review_sandbox(p, e, sandbox(p, e))
    assert r.source_checks_pass and not r.execution_authorized


@pytest.mark.parametrize("delta", [
    {"uid": 0}, {"uid": 1902}, {"gid": 0}, {"gid": 1902},
    {"binding_sha256": "f"*64}, {"boot_id": ROOT_UUID},
    {"expected_identity": False}, {"no_admin_or_sudo": False},
    {"no_capabilities": False}, {"no_new_privileges": False},
    {"private_mount_namespace": False}, {"toolchain_ro": False},
    {"only_private_scratch_writable": False}, {"unrelated_paths_hidden": False},
    {"network_isolated": False}, {"host_sockets_hidden": False},
    {"no_delegation_or_restart": False}, {"output_and_io_bounded": None},
    {"one_task_exclusive": False}, {"cpu_quota_percent": 26},
    {"memory_max_bytes": 256*MIB+1}, {"swap_max_bytes": 1},
    {"tasks_max": 33}, {"scratch_bytes": 64*MIB+1},
    {"scratch_inodes": 4097}, {"total_seconds": 301},
    {"execution_seconds": 271}, {"stop_seconds": 31},
    {"total_seconds": 299}, {"cpu_quota_percent": 0}, {"tasks_max": True},
    {"memory_max_bytes": 64*MIB-1},
])
def test_sandbox_negative(delta):
    p, e, _ = fixture()
    rejected(c.review_sandbox(p, e, replace(sandbox(p, e), **delta)))


def test_completion_positive_never_releases():
    p, e, _ = fixture()
    r = c.review_completion(p, e, completion(p, e))
    assert r.source_checks_pass and not r.execution_authorized


@pytest.mark.parametrize("delta", [
    {"binding_sha256": "f"*64}, {"boot_id": DATA_UUID},
    {"elapsed_seconds": 301}, {"max_poll_gap_seconds": 6}, {"exit_code": 1},
    {"stop_confirmed": False}, {"no_writers": False}, {"controls_intact": False},
    {"output_verified": False}, {"output_truncated": True},
    {"scratch_removed": False}, {"inputs_unchanged": False},
    {"evidence_verified": False}, {"evidence_verified_before_cleanup": False},
    {"evidence_bytes": 4*MIB+1}, {"evidence_bytes": 0},
    {"evidence_files": 17}, {"evidence_files": 0}, {"retention_days": 89},
    {"elapsed_seconds": True},
])
def test_completion_hold(delta):
    p, e, _ = fixture()
    r = c.review_completion(p, e, replace(completion(p, e), **delta))
    rejected(r)
    assert r.reasons[0].startswith("HOLD:")


def test_invalid_shapes():
    p, e, s = fixture()
    rejected(c.review_preflight(p, e, None, NOW))
    rejected(c.review_preflight(p, None, s, NOW))
    rejected(c.review_preflight(p, e, s, None))
    rejected(c.review_sandbox(p, e, None))
    rejected(c.review_completion(p, e, None))

def test_no_live_executor_or_cli_in_source():
    import ast
    from pathlib import Path

    tree = ast.parse(Path(c.__file__).read_text())
    imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imports.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                   for alias in node.names)
    assert imports == {"dataclasses", "enum", "hashlib", "json", "re"}
    assert not any(isinstance(n, ast.Name) and n.id in
                   {"open", "exec", "eval", "__import__", "__name__"}
                   for n in ast.walk(tree))
