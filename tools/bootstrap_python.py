"""Create a NEW hash-locked Arena venv; never deploy or upgrade an existing one."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request
import venv
import zipfile
from email.parser import Parser

ROOT = Path(__file__).resolve().parents[1]
INDEX = "https://pypi.org/simple"
PIP_URL = "https://files.pythonhosted.org/packages/81/58/267b69da183283de67d6f1567dca30b7725f556a5a96451a096e426097e4/pip-26.3.1-py3-none-any.whl"
CHESS_URL = "https://files.pythonhosted.org/packages/91/15/8cb0b4233688b6a526d1ca3545cc60c162057d7eef425d19cf656976d810/chess-2.0.0.tar.gz"
BUILD = "requirements-build.txt"
REGISTRY = "tools/android_release_registry_service.requirements.txt"
PROFILES = {
    "runtime": ("requirements-runtime-wheels.txt",),
    "dev": ("requirements-runtime-wheels.txt", "requirements-test.txt", REGISTRY),
    "registry": (REGISTRY,),
}
DECLARATIONS = {
    "runtime": "requirements.txt",
    "dev": "requirements-dev.txt",
    "registry": REGISTRY,
}
COMMON = ("--isolated", "--disable-pip-version-check", "--no-cache-dir")


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def single_pin(filename, package):
    pattern = rf"{re.escape(package)}==([0-9.]+) --hash=sha256:([0-9a-f]{{64}})"
    matches = [
        match.groups()
        for line in (ROOT / filename).read_text(encoding="utf-8").splitlines()
        if (match := re.fullmatch(pattern, line))
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one single-hash pin for {package}")
    return matches[0]


def pins(filename, active=()):
    """Read our restricted exact-pin declarations, including local -r links."""
    path = (ROOT / filename).resolve()
    if not path.is_relative_to(ROOT) or path in active:
        raise ValueError("Invalid requirements include")
    result = {}
    content = path.read_text(encoding="utf-8").replace("\\\n", " ")
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-r "):
            child = (path.parent / line[3:]).resolve()
            if not child.is_relative_to(ROOT):
                raise ValueError("Requirements include outside checkout")
            entries = pins(child.relative_to(ROOT), (*active, path))
        else:
            match = re.fullmatch(
                r"([A-Za-z0-9_.-]+)(?:\[crypto\])?==([0-9.]+)(?:\s+--hash=sha256:[0-9a-f]{64})+",
                line,
            )
            if not match:
                raise ValueError(f"Unsupported requirement in {path.name}")
            entries = {canonical(match[1]): match[2]}
        for name, version in entries.items():
            if name in result and result[name] != version:
                raise ValueError(f"Conflicting pin for {name}")
            result[name] = version
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Unexpected artifact redirect")


def fetch_artifact(url, filename, digest, directory):
    # Only two explicitly reviewed immutable artifact URLs use this bootstrap.
    if url not in (PIP_URL, CHESS_URL) or url.rsplit("/", 1)[-1] != filename:
        raise ValueError("Unexpected bootstrap artifact URL")
    target = directory / filename
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(url, timeout=30) as response:
        payload = response.read(16 * 1024 * 1024 + 1)
    if len(payload) > 16 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError(f"Artifact digest or size mismatch: {filename}")
    with target.open("xb") as stream:
        stream.write(payload)
    return target


def clean_env():
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("PIP_", "PYTHON"))
        and key.upper() not in ("VIRTUAL_ENV", "__PYVENV_LAUNCHER__")
    }
    env.update(PIP_CONFIG_FILE=os.devnull, PYTHONNOUSERSITE="1",
               SOURCE_DATE_EPOCH="1735689600")
    return env


def validate_chess_wheel(directory, version):
    wheels = list(directory.iterdir())
    expected = directory / f"chess-{version}-py3-none-any.whl"
    if wheels != [expected]:
        raise ValueError("Expected exactly one pure Python chess wheel")
    prefix = f"chess-{version}.dist-info/"
    permitted = {
        "chess/__init__.py", "chess/chesstb.py", "chess/engine.py", "chess/gaviota.py", "chess/pgn.py",
        "chess/polyglot.py", "chess/py.typed", "chess/svg.py", "chess/syzygy.py",
        "chess/variant.py",
        *(prefix + name for name in (
            "licenses/LICENSE.txt", "METADATA", "WHEEL", "top_level.txt", "RECORD",
        )),
    }
    with zipfile.ZipFile(expected) as archive:
        names = archive.namelist()
        if len(names) != len(permitted) or set(names) != permitted:
            raise ValueError("Unexpected chess wheel contents")
        wheel = Parser().parsestr(archive.read(prefix + "WHEEL").decode("utf-8"))
        metadata = Parser().parsestr(archive.read(prefix + "METADATA").decode("utf-8"))
        if (wheel.get("Root-Is-Purelib") != "true"
                or wheel.get_all("Tag") != ["py3-none-any"]
                or canonical(metadata.get("Name", "")) != "chess"
                or metadata.get("Version") != version):
            raise ValueError("Unexpected chess wheel metadata")
    return expected


def bootstrap(destination, profile):
    if sys.version_info < (3, 11):
        raise ValueError("Python >=3.11 required")
    if profile not in PROFILES:
        raise ValueError("Unknown dependency profile")
    build_pins = pins(BUILD)
    declared = pins(DECLARATIONS[profile])
    wheel_pins = {}
    for filename in PROFILES[profile]:
        for name, version in pins(filename).items():
            if name in wheel_pins and wheel_pins[name] != version:
                raise ValueError(f"Conflicting wheel pin for {name}")
            wheel_pins[name] = version
    chess_version = None
    if profile != "registry":
        chess_version, chess_digest = single_pin("requirements.txt", "chess")
        if "chess" in wheel_pins:
            raise ValueError("Chess must use the reviewed sdist, not a wheel fallback")
    expected_declared = dict(wheel_pins)
    if chess_version is not None:
        expected_declared["chess"] = chess_version
    if declared != expected_declared:
        raise ValueError("Profile declarations and wheel inputs disagree")
    for name in build_pins.keys() & declared.keys():
        if build_pins[name] != declared[name]:
            raise ValueError(f"Build/runtime pin mismatch for {name}")

    destination = Path(destination).absolute()
    # Refuse existing directories, files and symlinks, including failed venvs.
    destination.mkdir(mode=0o700, exist_ok=False)
    venv.EnvBuilder(with_pip=False).create(destination)
    python = destination / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env = clean_env()
    with tempfile.TemporaryDirectory(prefix="arena-python-", dir=destination.parent) as tmp:
        stage = Path(tmp)
        env.update(TMPDIR=str(stage), TEMP=str(stage), TMP=str(stage))
        tool_wheels, app_wheels, built = (stage / n for n in ("tools", "apps", "built"))
        for directory in (tool_wheels, app_wheels, built):
            directory.mkdir()
        pip_version, pip_digest = single_pin(BUILD, "pip")
        pip_wheel = fetch_artifact(
            PIP_URL, f"pip-{pip_version}-py3-none-any.whl", pip_digest, stage,
        )

        def run(*args, from_wheel=False, capture=False):
            entry = [str(pip_wheel) + "/pip"] if from_wheel else ["-m", "pip"]
            return subprocess.run(
                [str(python), "-I", *entry, *COMMON, *map(str, args)],
                cwd=stage, env=env, check=True, timeout=180,
                capture_output=capture, text=True,
            ).stdout

        def reqs(filenames):
            return [item for name in filenames for item in ("-r", str(ROOT / name))]

        locked = ("--require-hashes", "--no-deps", "--only-binary=:all:")
        run("download", *locked, "--index-url", INDEX, "--find-links", stage,
            "--dest", tool_wheels, *reqs((BUILD,)), from_wheel=True)
        run("install", *locked, "--no-index", "--find-links", tool_wheels,
            *reqs((BUILD,)), from_wheel=True)
        run("download", *locked, "--index-url", INDEX,
            "--dest", app_wheels, *reqs(PROFILES[profile]))
        if chess_version is not None:
            source = fetch_artifact(
                CHESS_URL, f"chess-{chess_version}.tar.gz", chess_digest, stage,
            )
            run("wheel", "--no-index", "--no-deps", "--no-build-isolation",
                "--wheel-dir", built, source)
            chess_wheel = validate_chess_wheel(built, chess_version)
            digest = hashlib.sha256(chess_wheel.read_bytes()).hexdigest()
            local_lock = stage / "chess-wheel.txt"
            local_lock.write_text(f"chess=={chess_version} --hash=sha256:{digest}\n",
                                  encoding="utf-8")
            print(f"Built {chess_wheel.name} SHA-256 {digest}", flush=True)
            run("install", *locked, "--no-index", "--find-links", built,
                "-r", local_lock)
        run("install", *locked, "--no-index", "--find-links", app_wheels,
            *reqs(PROFILES[profile]))
        run("check")
        installed = {
            canonical(item["name"]): item["version"]
            for item in json.loads(run("list", "--format=json", capture=True))
        }
        expected = {**build_pins, **declared}
        if installed != expected:
            raise ValueError("Installed inventory differs from the declared locked graph")
    print(f"Qualified dependency installation: {profile} ({len(expected)} pins)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--venv", required=True, type=Path)
    args = parser.parse_args()
    bootstrap(args.venv, args.profile)


if __name__ == "__main__":
    main()
