"""3B synthetic-only fixtures; keys are deterministic test keys, never provisioned."""
from dataclasses import replace
from hashlib import sha256
from pathlib import PurePosixPath
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import light_development_contract as c
from tools import light_development_evidence as v
from test_light_development_contract import fixture, sandbox, completion, BOOT, NOW

OWNER = Ed25519PrivateKey.from_private_bytes(b"\x01" * 32)
OBSERVER = Ed25519PrivateKey.from_private_bytes(b"\x02" * 32)
OTHER = Ed25519PrivateKey.from_private_bytes(b"\x03" * 32)
OWNER_KEY = OWNER.public_key().public_bytes_raw().hex()
OBSERVER_KEY = OBSERVER.public_key().public_bytes_raw().hex()
CHALLENGE = "a7" * 32
INVOCATION = "44444444-4444-4444-4444-444444444444"
NS = 10**9
STDOUT = {
    c.Operation.RUST_VERSION: (
        "rustc 1.100.1 (20ddd0171 2026-11-25)\n"
        "binary: rustc\ncommit-hash: 20ddd01716a87c0fcf06ae4752d85a4abc15bcdf\n"
        "commit-date: 2026-11-25\nhost: x86_64-unknown-linux-gnu\n"
        "release: 1.100.1\nLLVM version: 23.1.5\n"),
    c.Operation.CARGO_VERSION: "cargo 1.100.1 (3acc79c0c 2026-11-05)\n",
    c.Operation.RUST_TARGET: c.TARGET_LIBDIR + "\n",
    c.Operation.ADB_VERSION: (
        "Android Debug Bridge version 1.0.41\nVersion 37.0.3-16887417\n"
        f"Installed as {c.SDK}/platform-tools/adb\n"
        "Running on Linux 6.12.118+deb13-cloud-amd64 (x86_64)\n"),
    c.Operation.AAPT_VERSION: "Android Asset Packaging Tool, v0.2-13193326\n",
    c.Operation.CLANG_VERSION: (
        "Android (12470979, +pgo, +bolt, +lto, +mlgo, based on r522817c) "
        "clang version 18.0.3 (https://android.googlesource.com/toolchain/llvm-project "
        "d8003a456d14a3deb8054cdaa529ffbf02d9b262)\n"
        "Target: x86_64-unknown-linux-gnu\nThread model: posix\n"
        f"InstalledDir: {c.NDK}/toolchains/llvm/prebuilt/linux-x86_64/bin\n"),
}


def sign_p(p):
    return OWNER.sign(v.PIN_DOMAIN + v._canonical(p))


def sign_o(o):
    return OBSERVER.sign(v.OBS_DOMAIN + v._canonical(o))


def inputs(p, e):
    identities = {
        c.SDK: v.InputEntry(e.sdk, "directory", 0, 2),
        c.RUSTUP: v.InputEntry(e.rustup, "directory", 0, 2),
        p.argv[0]: v.InputEntry(e.executable, "executable", 4096, 1),
    }
    paths = {"/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2": "loader",
             "/usr/lib/x86_64-linux-gnu/libc.so.6": "library"}
    if p.operation is c.Operation.RUST_TARGET:
        paths[c.TARGET_LIBDIR + "/libstd-abcd1234.rlib"] = "target"

    def add(name, role):
        if name in identities:
            return
        mount = e.data if name.startswith("/data") else e.root
        kind = ("directory" if role == "directory" else
                "executable" if role == "loader" else "file")
        identity = c.PathIdentity(
            name, name, mount.device, mount.mount_id, 100 + len(identities),
            0, 0, 0o755 if kind != "file" else 0o644, "e"*64,
            None if role == "directory" else "1"*64, kind)
        identities[name] = v.InputEntry(identity, role, 0 if role == "directory" else 4096,
                                       2 if role == "directory" else 1)

    for name, role in paths.items():
        add(name, role)
    for name in tuple(identities):
        for parent in PurePosixPath(name).parents:
            add(str(parent), "directory")
    return tuple(identities[k] for k in sorted(identities))


def build(op=c.Operation.RUST_VERSION, *, edit_pins=lambda p: p):
    p, e, s = fixture(op)
    manifest = inputs(p, e)
    stdout = STDOUT[op]
    graph = tuple(sorted((v.Dependency(p.argv[0], x.identity.path)
                          for x in manifest if x.role in ("library", "loader")),
                         key=lambda edge:(edge.source,edge.target)))
    pins = v.Pins(p.source_sha, op, e, manifest, graph,
                  sha256(stdout.encode()).hexdigest(),
                  OBSERVER_KEY, "8"*64, 1902, 1902, INVOCATION,
                  CHALLENGE, NOW, NOW + 300*NS)
    pins = edit_pins(pins)
    p = c.make_plan(p.task_id, p.source_sha, v.policy_digest(pins),
                    v.inventory_digest(pins.inputs), op, p.executable_sha256)
    e = replace(pins.expected, binding_sha256=p.binding_sha256)
    pins = replace(pins, expected=e)
    # Preserve the synthetic free bytes in the frozen legacy wire fixture.
    s = replace(s, binding_sha256=p.binding_sha256, root_free_bytes=11*c.GIB+c.MIB,
                observed_ns=NOW, backup_observed_ns=NOW, backup_clear_until_ns=NOW+305*NS)
    obs = v.Observation(
        sha256(v._canonical(pins)).hexdigest(), CHALLENGE, INVOCATION,
        pins.observer_code_sha256, pins.observer_uid, pins.observer_gid, True, True,
        s, sandbox(p, e), replace(completion(p, e), elapsed_seconds=14),
        pins.inputs, pins.inputs, pins.dependencies, pins.dependencies, NOW+NS, NOW+2*NS, NOW+9*NS,
        NOW+10*NS, NOW+12*NS, NOW+14*NS,
        (NOW, NOW+5*NS, NOW+10*NS), stdout, "")
    return p, pins, obs


def review(p, pins, obs, *, ps=None, osig=None, **kw):
    args = dict(owner_key_hex=OWNER_KEY, expected_challenge=CHALLENGE,
                expected_boot_id=BOOT, expected_invocation_id=INVOCATION, now_ns=NOW+14*NS)
    args.update(kw)
    return v.review_signed(p, pins, sign_p(pins) if ps is None else ps,
                           obs, sign_o(obs) if osig is None else osig, **args)


def deny(r):
    assert not r.source_checks_pass and not r.execution_authorized and r.reasons


@pytest.mark.parametrize("op", list(c.Operation))
def test_exact_signed_success_shape(op):
    p, pins, o = build(op)
    r = review(p, pins, o)
    assert r.source_checks_pass, r.reasons
    assert r.execution_authorized is False


@pytest.mark.parametrize("op", list(c.Operation))
@pytest.mark.parametrize("change", ["empty", "prefix", "suffix", "crlf", "nul",
                                     "nonascii", "long", "stderr", "wrong-version"])
def test_strict_output(op, change):
    s = STDOUT[op]
    stderr = ""
    if change == "empty": s = ""
    if change == "prefix": s = "spoof\n" + s
    if change == "suffix": s += "extra\n"
    if change == "crlf": s = s.replace("\n", "\r\n")
    if change == "nul": s += "\x00"
    if change == "nonascii": s += "é"
    if change == "long": s = "x" * 4097
    if change == "stderr": stderr = "unexpected\n"
    if change == "wrong-version": s = s.replace("1.100.1", "1.100.2").replace(
        "37.0.3", "37.0.4").replace("0.2-13193326", "0.2-13193327").replace(
        "18.0.3", "18.0.4").replace("aarch64-linux-android", "x86_64-linux-android")
    assert not v.output_matches(op, s, stderr)


@pytest.mark.parametrize("kind", ["owner", "observer", "wrong-owner", "same-domain",
                                   "challenge", "boot", "invocation", "expired",
                                   "malformed-key", "short-signature"])
def test_signature_and_replay_bindings(kind):
    p, pins, o = build()
    if kind == "owner": deny(review(p, pins, o, ps=OTHER.sign(v.PIN_DOMAIN+v._canonical(pins))))
    elif kind == "observer": deny(review(p, pins, o, osig=OTHER.sign(v.OBS_DOMAIN+v._canonical(o))))
    elif kind == "wrong-owner": deny(review(p, pins, o, owner_key_hex=OTHER.public_key().public_bytes_raw().hex()))
    elif kind == "same-domain": deny(review(p, pins, o, osig=OBSERVER.sign(v.PIN_DOMAIN+v._canonical(o))))
    elif kind == "challenge": deny(review(p, pins, o, expected_challenge="b"*64))
    elif kind == "boot": deny(review(p, pins, o, expected_boot_id=INVOCATION))
    elif kind == "invocation": deny(review(p, pins, o, expected_invocation_id=BOOT))
    elif kind == "expired": deny(review(p, pins, o, now_ns=NOW+301*NS))
    elif kind == "malformed-key": deny(review(p, pins, o, owner_key_hex="z"*64))
    else: deny(review(p, pins, o, ps=b"bad"))


def test_observer_not_owner():
    p, pins, o = build(edit_pins=lambda x: replace(x, observer_key_hex=OWNER_KEY))
    deny(review(p, pins, o, osig=OWNER.sign(v.OBS_DOMAIN+v._canonical(o))))


def test_resealed_observation_cannot_change_pinned_output():
    p, pins, o = build(c.Operation.ADB_VERSION)
    changed = o.stdout.replace("6.12.118", "6.12.119")
    assert v.output_matches(p.operation, changed, "")
    deny(review(p, pins, replace(o, stdout=changed)))


def test_tampered_snapshot_invalid_signature():
    p, pins, o = build()
    deny(review(p, pins, replace(o, preflight=replace(o.preflight, root_free_bytes=12*c.GIB)),
                osig=sign_o(o)))


@pytest.mark.parametrize("change", ["missing-loader", "missing-lib", "missing-parent",
                                     "duplicate", "reordered", "hardlink", "wrong-uid",
                                     "wrong-device", "alias", "wrong-digest", "outside",
                                     "too-large", "target-missing", "inode-alias"])
def test_even_owner_signed_bad_inventory_refused(change):
    def edit(pins):
        entries = list(pins.inputs)
        exe = next(i for i, x in enumerate(entries) if x.role == "executable")
        lib = next(i for i, x in enumerate(entries) if x.role == "library")
        if change == "missing-loader": entries = [x for x in entries if x.role != "loader"]
        if change == "missing-lib": entries.pop(lib)
        if change == "missing-parent": entries = [x for x in entries if x.identity.path != "/usr"]
        if change == "duplicate": entries.insert(0, entries[0])
        if change == "reordered": entries.reverse()
        if change == "hardlink": entries[lib] = replace(entries[lib], links=2)
        if change == "wrong-uid": entries[exe] = replace(entries[exe], identity=replace(entries[exe].identity, uid=0))
        if change == "wrong-device": entries[lib] = replace(entries[lib], identity=replace(entries[lib].identity, device=(8,17)))
        if change == "alias": entries[lib] = replace(entries[lib], identity=replace(entries[lib].identity, realpath="/etc/passwd"))
        if change == "wrong-digest": entries[exe] = replace(entries[exe], identity=replace(entries[exe].identity, content_sha256="9"*64))
        if change == "outside": entries[lib] = replace(entries[lib], identity=replace(entries[lib].identity, path="/etc/passwd",realpath="/etc/passwd"))
        if change == "too-large": entries[lib] = replace(entries[lib], size=v.MAX_INPUT_BYTES+1)
        if change == "target-missing": entries = [x for x in entries if x.role != "target"]
        if change == "inode-alias":
            loader = next(x for x in entries if x.role == "loader")
            entries[lib] = replace(entries[lib], identity=replace(entries[lib].identity,inode=loader.identity.inode))
        return replace(pins, inputs=tuple(entries))
    p, pins, o = build(c.Operation.RUST_TARGET, edit_pins=edit)
    deny(review(p, pins, o))


@pytest.mark.parametrize("delta", [
    {"pin_sha256":"9"*64}, {"challenge":"b"*64}, {"invocation_id":BOOT},
    {"sandbox_ns":NOW-1}, {"started_ns":NOW}, {"finished_ns":NOW+271*NS},
    {"stopped_ns":NOW+40*NS}, {"evidence_ns":NOW+9*NS}, {"cleanup_ns":NOW+301*NS},
    {"polls_ns":(NOW,NOW+10*NS)}, {"polls_ns":(NOW,NOW,NOW+10*NS)},
    {"polls_ns":()}, {"polls_ns":(NOW,NOW+5*NS,NOW+11*NS)},
    {"stdout":"bad\n"}, {"stderr":"warning\n"},
])
def test_signed_bad_observation(delta):
    p, pins, o = build()
    deny(review(p, pins, replace(o, **delta)))


@pytest.mark.parametrize("part", ["before", "after"])
def test_exact_manifest_before_after(part):
    p, pins, o = build()
    entries = list(pins.inputs)
    i = next(i for i,x in enumerate(entries) if x.role == "library")
    entries[i] = replace(entries[i], identity=replace(entries[i].identity,content_sha256="9"*64))
    deny(review(p, pins, replace(o, **{"inputs_"+part:tuple(entries)})))


@pytest.mark.parametrize("section,delta", [
    ("preflight", {"backup_clear":False}),
    ("preflight", {"data_free_bytes":0}),
    ("sandbox", {"network_isolated":False}),
    ("sandbox", {"toolchain_ro":False}),
    ("completion", {"no_writers":False}),
    ("completion", {"output_verified":False}),
    ("completion", {"evidence_verified_before_cleanup":False}),
    ("completion", {"max_poll_gap_seconds":4}),
    ("completion", {"elapsed_seconds":13}),
    ("completion", {"elapsed_seconds":True}),
])
def test_signed_unacceptable_facts(section, delta):
    p, pins, o = build()
    deny(review(p, pins, replace(o, **{section:replace(getattr(o,section),**delta)})))


def test_pins_not_just_any_signed_policy():
    p, pins, o = build()
    altered = replace(pins, stdout_sha256="9"*64)
    deny(review(p, altered, replace(o, pin_sha256=sha256(v._canonical(altered)).hexdigest())))


def test_no_live_authority_source():
    import ast
    from pathlib import Path
    tree = ast.parse(Path(v.__file__).read_text())
    assert not any(isinstance(n, ast.Name) and n.id in
                   {"open", "exec", "eval", "__import__", "__name__"}
                   for n in ast.walk(tree))
    assert not any(isinstance(n, ast.Import) and any(a.name in
                   {"os", "subprocess", "socket", "pathlib"} for a in n.names)
                   for n in ast.walk(tree))

@pytest.mark.parametrize("change", ["missing-edge", "wrong-target", "duplicate",
                                     "noncanonical", "wrong-parent", "unreachable"])
def test_signed_invalid_dependency_graph(change):
    def edit(pins):
        edges = list(pins.dependencies)
        if change == "missing-edge": edges.pop(0)
        elif change == "wrong-target": edges[0] = replace(edges[0], target="/usr/lib/missing.so")
        elif change == "duplicate": edges.insert(0,edges[0])
        elif change == "noncanonical": edges.reverse()
        elif change == "wrong-parent": edges[0] = replace(edges[0],source="/")
        elif change == "unreachable":
            edges[0] = replace(edges[0],source=edges[1].target)
        return replace(pins,dependencies=tuple(edges))
    p,pins,o=build(edit_pins=edit)
    deny(review(p,pins,o))


@pytest.mark.parametrize("delta", [
    {"observer_code_sha256":"7"*64}, {"observer_uid":1901},
    {"observer_gid":1901}, {"observer_uid":True},
    {"protected_observer":False}, {"closure_complete":False},
    {"closure_complete":None}, {"dependencies_before":()},
    {"dependencies_after":()},
])
def test_observer_provenance_and_graph(delta):
    p,pins,o=build()
    deny(review(p,pins,replace(o,**delta)))


@pytest.mark.parametrize("delta", [
    {"observer_uid":1901}, {"observer_uid":True},
    {"observer_gid":-1}, {"observer_code_sha256":"x"*64},
    {"invocation_id":BOOT},
])
def test_owner_pins_observer_separation(delta):
    p,pins,o=build(edit_pins=lambda x:replace(x,**delta))
    deny(review(p,pins,o))

@pytest.mark.parametrize("delta", [
    {"total_seconds":13,"execution_seconds":9,"stop_seconds":1},
    {"execution_seconds":8},
    {"stop_seconds":1,"execution_seconds":9,"total_seconds":13},
])
def test_effective_deadlines_not_only_global(delta):
    p,pins,o=build()
    deny(review(p,pins,replace(o,sandbox=replace(o.sandbox,**delta))))


def test_preflight_stale_at_actual_start():
    p,pins,o=build()
    deny(review(p,pins,replace(o,started_ns=NOW+6*NS)))


def test_pinned_observer_group_not_executor_group():
    p,pins,o=build(edit_pins=lambda x:replace(x,observer_gid=1901))
    deny(review(p,pins,o))


def test_target_path_not_enough_without_library_inventory():
    p,pins,o=build(c.Operation.RUST_TARGET)
    assert v.output_matches(p.operation,o.stdout,"")
    altered=tuple(x for x in o.inputs_after if x.role!="target")
    deny(review(p,pins,replace(o,inputs_after=altered)))


def test_signed_pin_expected_source_and_inventory_must_match():
    p,pins,o=build()
    for delta in ({"source_sha":"f"*40},{"inventory_sha256":"f"*64},
                  {"policy_sha256":"f"*64},{"executable_sha256":"f"*64}):
        plan=c.make_plan(p.task_id,delta.get("source_sha",p.source_sha),
                         delta.get("policy_sha256",p.policy_sha256),
                         delta.get("inventory_sha256",p.inventory_sha256),
                         p.operation,delta.get("executable_sha256",p.executable_sha256))
        deny(review(plan,pins,o))


def test_repeated_review_is_not_a_replay_store_or_live_permission():
    p,pins,o=build()
    for _ in range(2):
        result=review(p,pins,o)
        assert result.source_checks_pass and not result.execution_authorized


def test_backup_window_must_cover_actual_start():
    p,pins,o=build()
    deny(review(p,pins,replace(o,preflight=replace(
        o.preflight,backup_clear_until_ns=NOW+301*NS))))

def test_declared_evidence_size_must_cover_signed_payloads():
    p,pins,o=build()
    deny(review(p,pins,replace(o,completion=replace(o.completion,evidence_bytes=1))))


def test_3a_shape_pass_is_not_authentication_or_actual_stdout_validation():
    p,pins,o=build()
    assert c.review_preflight(p,pins.expected,o.preflight,o.started_ns).source_checks_pass
    assert c.review_completion(p,pins.expected,o.completion).source_checks_pass
    # The unchanged 3A shape model is intentionally not an authority.
    # 3B refuses a substituted output even with a success-shaped completion.
    deny(review(p,pins,replace(o,stdout="forged output\n")))
    deny(review(p,pins,o,ps=b"\0"*64))
