"""Transient service entry, admission gate and Android build watchdog."""
import argparse
from datetime import datetime, timezone
import math
import os
import signal
import subprocess
import time
from pathlib import Path
from build_handoff import ATTEMPT, CREDENTIAL, Handoff
from build_admission import CheckpointCadence, PublishedGate, identity, resource_failures
from build_launcher import verify_source
from build_systemd import verify_limits
from build_preflight import MIB, STOP_GRACE_SECONDS, collect, evaluate, filesystem_failures
from build_storage import (TOOLCHAIN, StorageIdentityError, capacity_failures,
                           root_capacity, ROOT_FLOOR, INODE_RESERVE)

POLL_SECONDS = 2
CGROUP = Path("/sys/fs/cgroup")


def gate(profile, attempt, membership, root=Path("/sys/fs/cgroup")):
    if not ATTEMPT.fullmatch(attempt):
        raise ValueError("invalid attempt")
    expected = "/system.slice/arena-android-build-" + attempt + ".service"
    if membership.strip() != "0::" + expected:
        raise ValueError("wrong cgroup")
    directory = root / expected.lstrip("/")
    verify_limits(profile, directory)
    return directory


class Watchdog:
    """Pure decision engine; two consecutive pressure violations, hard disk/time."""
    def __init__(self, profile, start):
        self.profile, self.start, self.streak = profile, start, 0

    def check(self, *, now, filesystems, memory_psi, io_psi,
              available_ram, free_swap, oom_delta):
        if (type(now) not in (int, float) or not math.isfinite(now) or now < self.start
                or not filesystems):
            return "snapshot_unavailable"
        if any(type(x) is not int or x < 0 for x in
               (available_ram, free_swap, oom_delta)):
            return "snapshot_unavailable"
        if oom_delta:
            return "oom"
        if now - self.start >= self.profile.runtime_seconds - STOP_GRACE_SECONDS:
            return "timeout"
        failures = filesystem_failures(self.profile, filesystems, emergency=True)
        if failures:
            return "snapshot_unavailable" if any(not x.startswith("filesystem:") for x in failures) else "disk"
        if any(type(x) not in (int, float) or not math.isfinite(x) or not 0 <= x <= 100
               for x in (memory_psi, io_psi)):
            return "snapshot_unavailable"
        pressure = (max(memory_psi, io_psi) > self.profile.psi_max
                    or available_ram < 512 * 1024**2 or free_swap < 512 * 1024**2)
        self.streak = self.streak + 1 if pressure else 0
        return "pressure" if self.streak >= 2 else None


def build_plan(config, attempt):
    config.check_storage(host=False)
    paths = config.paths
    sdk = Path(paths["sdk"])
    ndk = sdk / "ndk/27.2.12479018"
    if not (ndk / "build/cmake/android.toolchain.cmake").is_file():
        raise ValueError("pinned Android NDK unavailable")
    if not (Path(config.java_home) / "bin/javac").is_file():
        raise ValueError("JDK unavailable")
    home = Path(paths["android_home"]) / ("home-" + attempt)
    gradle = Path(paths["gradle"]) / ("gradle-" + attempt)
    tmp = Path(paths["tmp"]) / ("tmp-" + attempt)
    for directory in (home, gradle, tmp):
        directory.mkdir(mode=0o700)
    profile = config.profile
    jvm = f"-Xmx{profile.jvm_heap // MIB}m -XX:MaxMetaspaceSize={profile.jvm_metaspace // MIB}m"
    (gradle / "gradle.properties").write_text(
        "org.gradle.daemon=false\norg.gradle.parallel=false\n"
        "org.gradle.configuration-cache=false\n"
        f"org.gradle.workers.max={profile.workers}\norg.gradle.jvmargs={jvm}\n"
    )
    env = {
        "PATH": f'{config.java_home}/bin:{paths["cargo"]}/bin:/usr/local/bin:/usr/bin:/bin',
        "LANG": "C.UTF-8", "CI": "true", "HOME": str(home),
        "TMPDIR": str(tmp), "TMP": str(tmp), "TEMP": str(tmp), "RUNNER_TEMP": str(tmp),
        "ANDROID_USER_HOME": str(home / ".android"),
        "ANDROID_HOME": str(sdk), "ANDROID_SDK_ROOT": str(sdk), "NDK_HOME": str(ndk),
        "JAVA_HOME": config.java_home, "GRADLE_USER_HOME": str(gradle),
        "CARGO_HOME": paths["cargo"], "RUSTUP_HOME": paths["rustup"],
        "npm_config_cache": paths["npm"], "CARGO_TARGET_DIR": paths["target"],
        "CARGO_BUILD_JOBS": str(profile.workers),
        "CMAKE_BUILD_PARALLEL_LEVEL": str(profile.workers),
        "JAVA_TOOL_OPTIONS": jvm + f" -Djava.io.tmpdir={tmp} -Duser.home={home}",
    }
    if config.storage is not None:
        rust_bin = Path(paths["rustup"]) / "toolchains" / TOOLCHAIN / "bin"
        env.update(RUSTUP_TOOLCHAIN=TOOLCHAIN, RUSTUP_AUTO_INSTALL="0",
                   RUSTUP_NO_UPDATE_CHECK="1", ANDROID_NDK_HOME=str(ndk))
        env["PATH"] = str(rust_bin) + ":" + str(sdk / "platform-tools") + ":" + str(sdk / "build-tools/36.0.0") + ":" + env["PATH"]
    tauri = "./node_modules/.bin/tauri"
    return env, (
        ("npm", "ci", "--no-audit", "--no-fund"),
        (tauri, "android", "init", "--ci", "--skip-targets-install"),
        ("/usr/bin/python3", "android/inject_package_installer.py"),
        ("/usr/bin/python3", "android/force_extracted_native_libs.py"),
        ("/usr/bin/bash", "android/build_embedded_llama.sh"),
        (tauri, "android", "build", "--apk", "--target", "aarch64", "--ci", "--debug"),
    )


def oom_events(directory):
    lines = [line.split() for line in (directory / "memory.events").read_text().splitlines()]
    counts = [fields[1:] for fields in lines if fields[:1] == ["oom"]]
    if len(counts) != 1 or len(counts[0]) != 1 or not counts[0][0].isdigit():
        raise ValueError("missing cgroup OOM counter")
    return int(counts[0][0])


def monitor(commands, *, root, env, check, output=None, spawn=subprocess.Popen, sleep=time.sleep,
            admission_check=None, checkpoint_clock=time.monotonic, admission_valid=None):
    """A nonzero supervisor exit makes systemd stop the whole service cgroup."""
    exit_codes = {"pressure": 71, "disk": 72, "timeout": 73,
                  "oom": 74, "snapshot_unavailable": 75, "storage_identity": 77}
    cadence = None if admission_check is None else CheckpointCadence(admission_check, checkpoint_clock)
    def allowed(force=False):
        return ((cadence is None or cadence.allowed(force=force))
                and (admission_valid is None or admission_valid() is True))
    for argv in commands:
        if not allowed(force=True):
            return 70
        if reason := check():
            return exit_codes[reason]
        if admission_valid is not None and admission_valid() is not True:
            return 70
        child = spawn(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                      stdout=output, stderr=subprocess.STDOUT)
        while True:
            if not allowed():
                return 70
            if reason := check():
                return exit_codes[reason]
            result = child.poll()
            if result is not None:
                if result:
                    return 1
                break
            sleep(POLL_SECONDS)
    return 0


def run(config, attempt, sha, directory, start, *, admission_check=None, admission_valid=None):
    try:
        mount_signature = config.check_storage(host=False)
    except (OSError, ValueError, TypeError):
        return 77
    worktree = Path(config.paths["worktree"])
    verify_source(worktree, sha)
    snapshot = collect(config.profile, config.paths, config.backup, disk_budgets=config.budgets)
    reasons = evaluate(config.profile, snapshot, datetime.now(timezone.utc))
    reasons += capacity_failures(snapshot.filesystems)
    if admission_check is not None:
        reasons += resource_failures(config.profile, snapshot.filesystems)
    if reasons:
        print("Build admission denied:", ", ".join(reasons), flush=True)
        return 70
    watchdog = Watchdog(config.profile, start)

    next_sample = start

    def check():
        nonlocal next_sample
        now = time.monotonic()
        # Check mount/profile on every phase gate, even between resource samples.
        try:
            if config.check_storage(host=False) != mount_signature:
                return "storage_identity"
        except (OSError, ValueError, TypeError):
            return "storage_identity"
        # Sample the independent floor on every phase gate, not only polls.
        try:
            root_device, root_free, root_inodes = root_capacity()
            if root_free < ROOT_FLOOR or root_inodes < INODE_RESERVE:
                return "disk"
        except (OSError, ValueError, TypeError):
            return "snapshot_unavailable"
        if now < next_sample:
            return None
        next_sample = now + POLL_SECONDS
        try:
            oom = oom_events(directory)
            if oom:
                return "oom"
            data = collect(config.profile, config.paths, config.backup, disk_budgets=config.budgets)
            if capacity_failures(data.filesystems, emergency=True):
                return "disk"
            if admission_check is not None:
                shared_failures = resource_failures(config.profile, data.filesystems, emergency=True)
                if shared_failures:
                    return ("disk" if all(x.startswith("filesystem:") or x == "shared_primary_reserve"
                                          for x in shared_failures) else "snapshot_unavailable")
            return watchdog.check(
                now=now, filesystems=data.filesystems,
                memory_psi=max(data.memory_psi, data.memory_psi_full),
                io_psi=max(data.io_psi, data.io_psi_full), available_ram=data.available_ram,
                free_swap=data.free_swap, oom_delta=oom,
            )
        except (OSError, ValueError, KeyError, IndexError):
            return "snapshot_unavailable"

    if admission_check is not None:
        try:
            if (admission_check() is not True or
                    (admission_valid is not None and admission_valid() is not True)):
                return 70
        except Exception:
            return 70
    try:
        if config.check_storage(host=False) != mount_signature:
            return 77
        current = collect(config.profile, config.paths, config.backup, disk_budgets=config.budgets)
        if (evaluate(config.profile, current, datetime.now(timezone.utc))
                or capacity_failures(current.filesystems)
                or (admission_check is not None and resource_failures(config.profile, current.filesystems))):
            return 70
        if admission_valid is not None and admission_valid() is not True:
            return 70
        env, commands = build_plan(config, attempt)
    except (OSError, ValueError, TypeError):
        return 77 if config.storage is not None else 70
    try:
        log = Path(config.paths["logs"]) / (attempt + ".log")
        with log.open("xb", buffering=0) as output:
            status = monitor(commands, root=worktree / "remote_worker_gui", env=env,
                             check=check, output=output, admission_check=admission_check,
                             admission_valid=admission_valid)
    except OSError:
        return 1
    try:
        if config.check_storage(host=False) != mount_signature:
            return 77
    except (OSError, ValueError, TypeError):
        return 77
    if status == 0:
        try:
            _, available, inodes = root_capacity()
            if available < ROOT_FLOOR or inodes < INODE_RESERVE:
                return 72
        except (OSError, ValueError, TypeError):
            return 75
        # A retained successful unit must contain no toolchain processes.
        # Any leftovers make the supervisor fail so KillMode tears them down.
        members = set((directory / "cgroup.procs").read_text().split())
        if members != {str(os.getpid())}:
            return 1
    return status


def cancelled(signum, frame):
    raise SystemExit(76)


def main():
    signal.signal(signal.SIGUSR1, cancelled)
    start = time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--reservation-id", required=True)
    parser.add_argument("--generation", type=int, required=True)
    parser.add_argument("--reserved-revision", type=int, required=True)
    args = parser.parse_args()
    try:
        credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
        with (credentials / CREDENTIAL).open("rb") as stream:
            config = Handoff.decode(stream.read(16385), args.attempt, args.sha, args.digest, host=False)
        config.require_bound_storage()
        if os.geteuid() == 0 or Path.cwd() != Path(config.paths["worktree"]):
            raise ValueError("unexpected build identity or working directory")
        directory = gate(config.profile, args.attempt, Path("/proc/self/cgroup").read_text(), CGROUP)
        admission = PublishedGate(identity(config,args.attempt,args.sha,host=False),
            args.reservation_id,args.generation,args.reserved_revision,
            Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-",""),
            os.environ["INVOCATION_ID"])
        # Park before any preflight work or plan allocation. The initial
        # bind checkpoint must come from the independent controller.
        if not admission.check():
            return 70
        return run(config, args.attempt, args.sha, directory, start,
                   admission_check=admission.check, admission_valid=admission.valid)
    except StorageIdentityError:
        print("Build storage identity refused", flush=True)
        return 77
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        print("Build entry failed:", type(exc).__name__, flush=True)
        return 70


if __name__ == "__main__":
    raise SystemExit(main())
