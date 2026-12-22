import copy
import subprocess

import pytest

from tools import android_release_fingerprint as fp


def evidence():
    return {
        "schema": 1,
        "source": {"sha": "a" * 40, "tree": "b" * 40, "gitlinks": {"vendor/llama": "c" * 40}},
        "workflow_sha": "d" * 40, "version_code": 1005, "version_name": "0.1.4",
        "package": fp.PACKAGE, "abi": "arm64-v8a", "mode": "release",
        "toolchain": {name: "1.2.3" for name in fp.TOOLCHAIN},
        "files": {name: {"input": "e" * 64} for name in fp.FILE_GROUPS},
    }


def test_canonical_order():
    original = evidence()
    reversed_keys = dict(reversed(list(original.items())))
    assert fp.build_fingerprint(original) == fp.build_fingerprint(reversed_keys)


@pytest.mark.parametrize("field", ["version_code", "version_name", "workflow_sha",
                                   "source", "toolchain", "files"])
def test_changed_input_changes_fingerprint(field):
    original = evidence()
    changed = copy.deepcopy(original)
    if field == "version_code":
        changed[field] += 1
    elif field == "version_name":
        changed[field] = "0.1.5"
    elif field == "workflow_sha":
        changed[field] = "f" * 40
    elif field == "source":
        changed[field]["gitlinks"]["vendor/llama"] = "f" * 40
    elif field == "toolchain":
        changed[field]["rustc"] = "1.2.4"
    else:
        changed[field]["generated_manifest"]["input"] = "f" * 64
    assert fp.build_fingerprint(original) != fp.build_fingerprint(changed)


@pytest.mark.parametrize("fault", ["missing", "unknown", "missing_tool", "missing_group",
                                   "empty_group", "bad_digest", "wrong_abi", "bool_code"])
def test_incomplete_evidence_fails_closed(fault):
    value = evidence()
    if fault == "missing":
        del value["source"]
    elif fault == "unknown":
        value["toolchain"]["rustc"] = "stable"
    elif fault == "missing_tool":
        del value["toolchain"]["node"]
    elif fault == "missing_group":
        del value["files"]["generator"]
    elif fault == "empty_group":
        value["files"]["workflow"] = {}
    elif fault == "bad_digest":
        value["files"]["workflow"]["input"] = "x"
    elif fault == "wrong_abi":
        value["abi"] = "x86_64"
    else:
        value["version_code"] = True
    with pytest.raises(fp.FingerprintError):
        fp.build_fingerprint(value)


def test_file_digest_and_symlink(tmp_path):
    path = tmp_path / "input"
    path.write_text("first")
    before = fp.file_digest(path)
    path.write_text("second")
    assert before != fp.file_digest(path)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(fp.FingerprintError):
        fp.file_digest(link)


def test_actual_checkout_and_dirty_source(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args]).decode().strip()
    git("init", "-q")
    (tmp_path / "source").write_text("first")
    git("add", "source")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "test")
    sha = git("rev-parse", "HEAD")
    assert fp.source_snapshot(tmp_path, sha)["tree"] == git("rev-parse", "HEAD^{tree}")
    with pytest.raises(fp.FingerprintError):
        fp.source_snapshot(tmp_path, "0" * 40)
    (tmp_path / "source").write_text("changed")
    with pytest.raises(fp.FingerprintError, match="dirty"):
        fp.source_snapshot(tmp_path, sha)


def test_collect_files_rejects_escape_duplicate_and_missing(tmp_path):
    (tmp_path / "input").write_text("data")
    assert set(fp.collect_files(tmp_path, ["input"])) == {"input"}
    for paths in (["../input"], ["input", "input"], ["missing"], []):
        with pytest.raises(fp.FingerprintError):
            fp.collect_files(tmp_path, paths)


def test_collect_prepared_inputs(tmp_path, monkeypatch):
    import json
    root = tmp_path / "repo"
    worker = root / "remote_worker_gui"
    def write(path, content="data"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path
    config = worker / "src-tauri/tauri.conf.json"
    write(config, json.dumps({"identifier": fp.PACKAGE, "version": "0.1.4",
                              "bundle": {"android": {"versionCode": 1005,
                                                     "autoIncrementVersionCode": False}}}))
    for path in ("package-lock.json", "src-tauri/Cargo.lock", "android/arena_llama_bridge.cpp",
                 "android/build_embedded_llama.sh",
                 "src-tauri/gen/android/app/src/main/AndroidManifest.xml",
                 "src-tauri/gen/android/gradle/wrapper/gradle-wrapper.properties"):
        write(worker / path)
    write(worker / "src-tauri/gen/android/app/tauri.properties",
          "tauri.android.versionCode=1005\ntauri.android.versionName=0.1.4")
    write(root / "resolved.txt", "resolution")
    workflow = write(tmp_path / "workflow.yml")
    source = evidence()["source"]
    monkeypatch.setattr(fp, "git", lambda root, *args:
                        (source["tree"] if args[-1] == "HEAD^{tree}" else source["sha"]).encode())
    monkeypatch.setattr(fp, "source_snapshot", lambda *args: source)
    monkeypatch.setattr(fp, "collect_toolchain", lambda *args, **kw: evidence()["toolchain"])
    observed = {"cmake": "cmake version 4.5.2", "ninja": "1.13.2", "native_tools_sha256": "a" * 64}
    monkeypatch.setattr(fp, "observe_native", lambda *args: observed)
    kwargs = dict(source=source, workflow_sha="d" * 40, workflow_file=workflow,
                  sdk=tmp_path, native_source=tmp_path, native_sha="a" * 40,
                  dependency_files=["resolved.txt"], version_code=1005, version_name="0.1.4")
    from scripts import tauri_android_module as isolated
    module = worker / "src-tauri/gen/android" / isolated.MODULE / "src/main/Test.kt"
    write(module, "isolated Kotlin")
    manifest = write(worker / "src-tauri/gen/android" / isolated.MANIFEST, "verified manifest")
    def module_inputs(*args, **kw):
        assert kw == {"generated": True, "allow_build": True}
        base = worker / "src-tauri/gen/android"
        return {str(p.relative_to(base)): fp.file_digest(p) for p in (module, manifest)}
    monkeypatch.setattr(isolated, "verify", module_inputs)
    first = fp.collect_build_inputs(root, **kwargs)
    assert first["files"]["native_sources"]["native-toolchain-observed-v1"] == fp.canonical_digest(observed)
    observed["native_tools_sha256"] = "b" * 64
    assert fp.build_fingerprint(fp.collect_build_inputs(root, **kwargs)) != fp.build_fingerprint(first)
    observed["native_tools_sha256"] = "a" * 64
    assert first["files"]["generated_gradle"][module.relative_to(root).as_posix()] == fp.file_digest(module)
    write(module, "changed isolated Kotlin")
    assert fp.build_fingerprint(fp.collect_build_inputs(root, **kwargs)) != fp.build_fingerprint(first)
    write(module, "isolated Kotlin")

    write(root / "resolved.txt", "changed")
    second = fp.collect_build_inputs(root, **kwargs)
    assert fp.build_fingerprint(first) != fp.build_fingerprint(second)
    with pytest.raises(fp.FingerprintError, match="effective"):
        fp.collect_build_inputs(root, **(kwargs | {"version_code": 1006}))
    with pytest.raises(fp.FingerprintError, match="dependency"):
        fp.collect_build_inputs(root, **(kwargs | {"dependency_files": []}))


def test_collect_toolchain_reads_actual_revisions(tmp_path, monkeypatch):
    packages = {"platforms/android-37.2": "2", "platforms/android-36": "2",
                "ndk/30.0.16248370": "30.0.16248370", "build-tools/37.0.0": "37.0.0",
                "build-tools/36.0.0": "36.0.0", "cmdline-tools/24.0": "24.0",
                "platform-tools": "37.0.3"}
    for package, version in packages.items():
        path = tmp_path / package / "source.properties"
        path.parent.mkdir(parents=True)
        path.write_text("Pkg.Revision = " + version + "\n")
    platform = tmp_path / "platforms/android-37.2/source.properties"
    platform.write_text("Pkg.Revision=2\nAndroidVersion.ApiLevel=37.2\n"
                        "AndroidVersion.ExtensionLevel=24\nAndroidVersion.PreviewSdkInt=0\n")
    java = 'openjdk version "27.0.1.1" 2026-11-18\nOpenJDK Runtime Environment Temurin-27.0.1.1+4 (build 27.0.1.1+4)'
    monkeypatch.setattr(fp, "command_version", lambda cwd, *args:
                        java if args == ("java", "-version") else " ".join(args) + " 1.2.3")
    monkeypatch.setattr(fp, "observe_native", lambda *args: {"cmake": "cmake version 4.5.2", "ninja": "1.13.2"})
    result = fp.collect_toolchain(tmp_path, tmp_path)
    assert set(result) == fp.TOOLCHAIN
    assert result["ndk"] == "30.0.16248370"
    assert result["build_tools"] == "37.0.0"
    assert result["sdk"] == "2"
    assert result["gradle"].startswith("./gradlew")
    assert result["java"] == java
    for wrong in ('openjdk version "21.0.13"', java.replace("+4", "+5"),
                  java.replace("Temurin", "Other"), ""):
        with monkeypatch.context() as m:
            m.setattr(fp, "command_version", lambda *args: wrong)
            with pytest.raises(fp.FingerprintError, match="unqualified Temurin"):
                fp.collect_toolchain(tmp_path, tmp_path)

    for package, value in packages.items():
        path = tmp_path / package / "source.properties"
        previous = path.read_text()
        path.write_text("Pkg.Revision=unknown\n")
        with pytest.raises(fp.FingerprintError):
            fp.collect_toolchain(tmp_path, tmp_path)
        path.write_text(previous)
    previous = platform.read_text()
    platform.write_text(previous.replace("ApiLevel=37.2", "ApiLevel=37.0"))
    with pytest.raises(fp.FingerprintError):
        fp.collect_toolchain(tmp_path, tmp_path)
    platform.write_text(previous + "Pkg.Revision=2\n")
    with pytest.raises(fp.FingerprintError):
        fp.collect_toolchain(tmp_path, tmp_path)


@pytest.mark.parametrize("fault", [None, "missing", "symlink", "duplicate", "digest",
                                   "source", "tree", "workflow", "version", "code", "workflow_file", "gitlinks", "truncated"])
def test_verify_build_evidence_boundary(tmp_path, fault):
    import json
    value = evidence()
    workflow = tmp_path / "workflow.yml"
    workflow.write_text("trusted workflow")
    value["files"]["workflow"] = {"trusted-release.yml": fp.file_digest(workflow)}
    expected = fp.build_fingerprint(value)
    path = tmp_path / "BUILD-EVIDENCE.json"
    kwargs = dict(expected=expected, source_sha=value["source"]["sha"],
                  source_tree=value["source"]["tree"], workflow_sha=value["workflow_sha"],
                  workflow_file=workflow, source_tree_response={"sha": value["source"]["tree"],
                      "truncated": False, "tree": [{"path": k, "sha": v, "mode": "160000", "type": "commit"}
                          for k, v in value["source"]["gitlinks"].items()]}, version_code=value["version_code"],
                  version_name=value["version_name"])
    path.write_text(json.dumps(value))
    if fault == "missing":
        path.unlink()
    elif fault == "symlink":
        target = tmp_path / "other.json"
        path.rename(target)
        path.symlink_to(target)
    elif fault == "duplicate":
        path.write_text('{"schema":1,' + json.dumps(value)[1:])
    elif fault == "digest":
        kwargs["expected"] = "0" * 64
    elif fault in ("source", "tree", "workflow"):
        kwargs[{"source": "source_sha", "tree": "source_tree", "workflow": "workflow_sha"}[fault]] = "0" * 40
    elif fault == "version":
        kwargs["version_name"] = "0.1.5"
    elif fault == "code":
        kwargs["version_code"] += 1
    elif fault == "gitlinks":
        kwargs["source_tree_response"]["tree"] = []
    elif fault == "truncated":
        kwargs["source_tree_response"]["truncated"] = True
    elif fault == "workflow_file":
        workflow.write_text("substituted workflow")
    if fault is None:
        assert fp.verify_build_evidence(path, **kwargs) == expected
    else:
        with pytest.raises(fp.FingerprintError):
            fp.verify_build_evidence(path, **kwargs)


def test_workflow_build_evidence_isolation_and_handoff():
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/worker-android-trusted-release.yml").read_text()
    build = workflow.split("\n  build:\n")[1].split("\n  attest:\n")[0]
    attest = workflow.split("\n  attest:\n")[1].split("\n  sign:\n")[0]
    sign = workflow.split("\n  sign:\n")[1].split("\n  publish:\n")[0]
    publish = workflow.split("\n  publish:\n")[1].split("\n  reconcile:\n")[0]
    assert build.index("source_snapshot(") < build.index("configure \\") < build.index("collect_build_inputs(")
    assert build.index("tauri android build") < build.index(":app:dependencies") < build.index("collect_build_inputs(")
    assert "BUILD-EVIDENCE.json" in build and "BUILD-EVIDENCE.json" in attest
    assert "ref=$GITHUB_SHA" in build and "ref=$GITHUB_SHA" in attest
    assert attest.index("verify_build_evidence(") < attest.index(" attest --remote-writes ")
    assert sign.index("verify-attestation") < sign.index("KEYSTORE_B64:")
    assert publish.index("record-signed") < publish.index("claim-publication")
    for job in (attest, sign, publish):
        assert '--build-fingerprint "$BUILD_FINGERPRINT"' in job
        assert "actions/checkout" not in job
    for job in (build, attest, publish):
        assert "secrets." not in job
    assert "Build fingerprint: $BUILD_FINGERPRINT" in sign


def test_current_native_record_gate_preserves_historical_validation(tmp_path):
    import json
    value = evidence()
    original = fp.build_fingerprint(value)
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(value))
    with pytest.raises(fp.FingerprintError, match="native toolchain record"):
        fp.verify_native_record(path, original)
    assert fp.build_fingerprint(value) == original
    value["toolchain"].update(ndk="30.0.16248370", cmake="cmake version 4.5.2",
                              ninja="1.13.2")
    path.write_text(json.dumps(value))
    with pytest.raises(fp.FingerprintError, match="missing observed"):
        fp.verify_native_record(path, fp.build_fingerprint(value))
    value["files"]["native_sources"]["native-toolchain-observed-v1"] = "a" * 64
    path.write_text(json.dumps(value))
    fp.verify_native_record(path, fp.build_fingerprint(value))
    with pytest.raises(fp.FingerprintError, match="fingerprint differs"):
        fp.verify_native_record(path, original)


def test_gradle_report_normalization_removes_volatile_console_output():
    from tools.android_release_fingerprint import normalize_gradle_report
    config = "universalReleaseRuntimeClasspath"
    graph = config + " - Runtime classpath\n+--- one:two:3\n|    \\--- three:four:5\n\\--- project ':tauri-android'\n\n"
    first = normalize_gradle_report("warning\n" + graph + "BUILD SUCCESSFUL in 23s\n", config)
    second = normalize_gradle_report(graph + "BUILD SUCCESSFUL in 39s\n", config)
    assert first == second
    assert "one:two:3" in first
    assert first != normalize_gradle_report(graph.replace("one:two:3", "one:two:4") + "BUILD SUCCESSFUL in 23s\n", config)
    for broken in (graph, graph + "FAILED\nBUILD SUCCESSFUL in 1s\n",
                   graph + graph + "BUILD SUCCESSFUL in 1s\n"):
        with pytest.raises(fp.FingerprintError):
            normalize_gradle_report(broken, config)
