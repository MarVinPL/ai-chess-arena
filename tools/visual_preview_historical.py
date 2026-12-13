"""One independently pinned historical WWW capture. No producer or installer."""
from __future__ import annotations

import json
import os
import stat
import tempfile
from datetime import timedelta
from contextlib import contextmanager
from pathlib import Path

from tools import visual_preview as vp
from tools import visual_preview_clock as clock
from tools import visual_preview_gallery as gallery
from tools import visual_preview_github as github
from tools import visual_preview_workflows as wf

MODE = "historical-github-www"
# Storage identity only; not a new capture or execution identity.
STORAGE_ID = "8328e1c0-df66-45a6-a955-93b3ccdb53a1"
ARTIFACT_ID = 15655962430
REPO_ID = 1455990629
APPROVAL = Path("/etc/arena-visual-preview/import.json")
MAX_HANDOFF_NS = 60 * clock.NS


def approved_receipt():
    """Independent review of PR575, CI logs, Git tree and artifact metadata."""
    capture = dict(
        repository=vp.REPOSITORY, platform="www",
        source_sha="41fb736cbcb6b68f88c9fc94acf859882f5a7f16",
        version="git-41fb736cbcb6", run_id=46974443492, run_attempt=1,
        job_id=143797861726, pr=575, runner="github-hosted-standard",
        runner_image="ubuntu24-20261129.29.1", runtime="chromium",
        runtime_version="158.0.8127.88", data_profile="synthetic-offline",
        created_at="2026-12-02T21:29:01Z")
    source = dict.fromkeys(vp.SOURCE_FIELDS)
    source.update({k:capture[k] for k in ("repository", "platform", "source_sha",
                   "version", "run_id", "run_attempt", "job_id", "pr")})
    source.update(kind="web-checkout", build_sha=capture["source_sha"],
                  workflow_sha="a5cde71013da94eb6f8ed730d254ced258cb1393",
                  input_sha256="60bae05d9aae17ccb6232822242a5b82239174d0dda960657347f2556206e7a1")
    original = dict(schema=1, artifact_id=ARTIFACT_ID,
                    artifact_name=vp.artifact_name(capture), archive_size=3010204,
                    archive_sha256="ce22a53a23a89a3a50b711f2726002bb869466211d220e1a7efde19c95e61cdd",
                    manifest_sha256="acffb841f8f7d2f0b730828bc96f63065eee0b6fad0adc4a41cc1dac47cdd752",
                    artifact_created_at="2026-12-02T21:29:10Z",
                    artifact_expires_at="2026-12-09T21:29:07Z",
                    retention_days=7, capture=capture, source=source)
    return dict(schema=3, kind=MODE, capture_id=STORAGE_ID, protected=True,
                original=original)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def validate_receipt(receipt, lower):
    # Compare canonical JSON, not Python equality (True == 1).
    vp.require(canonical(receipt) == canonical(approved_receipt()),
               "historical receipt differs from independent pin")
    original = receipt["original"]
    vp.require(wf.receipt_key(original, {"id":original["artifact_id"],
                  "digest":"sha256:"+original["archive_sha256"]}) in wf.LEGACY_RECEIPTS,
               "historical source not independently approved")
    return gallery.validate_receipt(original, lower)


def boot_id():
    value = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    vp.require(vp.matches(value, clock.BOOT), "invalid boot identity")
    return value


def check_current(observation, expiry):
    # Bound time spent after the qualified sample, including approval I/O.
    tick = clock.boot_tick()
    vp.require(observation.sample_tick <= tick < observation.deadline_tick,
               "historical lease elapsed or monotonic rollback")
    delta = tick-observation.sample_tick
    vp.require(observation.now + timedelta(microseconds=(clock.upper_elapsed(delta)+999)//1000)
               < expiry, "historical artifact expired")
    return tick


class Window:
    """One current qualified lease; no caller-supplied wall clock."""
    def __init__(self):
        self.clock = clock.LeaseClock(purposes=(clock.IMPORT,))
        self.boot = boot_id()
        self.last = None

    def observe(self):
        value = self.clock.observe()
        vp.require(value.purpose == clock.IMPORT and value.grant[2] == self.boot
                   and boot_id() == self.boot and value.lower <= value.now
                   and (self.last is None or
                        (value.grant == self.last.grant and value.deadline_tick == self.last.deadline_tick
                         and value.sample_tick >= self.last.sample_tick
                         and value.lower >= self.last.lower and value.now >= self.last.now)),
                   "historical import lease changed")
        check_current(value, validate_receipt(approved_receipt(), value.lower))
        self.last = value
        return value


def protected_main(api):
    branch = api.get("branches/main")
    main = branch.get("commit", {}).get("sha")
    vp.require(branch.get("protected") is True and vp.valid_hex(main, vp.SHA),
               "protected main unavailable")
    return main


def handoff(receipt, main, window, observation):
    original = receipt["original"]
    vp.require(observation.purpose == clock.IMPORT and observation.grant[2] == window.boot,
               "historical handoff requires import grant")
    return dict(schema=2, purpose=observation.purpose, lease_generation=observation.generation,
                artifact_id=original["artifact_id"],
                manifest_sha256=original["manifest_sha256"],
                archive_sha256=original["archive_sha256"], main_sha=main,
                boot_id=window.boot, checked_tick=observation.sample_tick,
                lease_deadline_tick=observation.deadline_tick)


def scratch_preflight(parent):
    """No root-filesystem fallback for the bounded GET/ZIP staging."""
    from tools import visual_preview_volume as volume
    vp.require(parent.is_relative_to(volume.DATA/"development")
               and parent.resolve() == parent and parent.is_dir(),
               "historical scratch must be on /data/development")
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        vp.require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
                   "historical scratch parent not private")
        table = volume.mounts(Path("/proc/self/mountinfo").read_text())
        data = os.open(volume.DATA, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            dev = volume.devnum(os.fstat(data).st_dev)
            vp.require(dev == volume.load_config()["data_device"]
                       and os.fstat(data).st_dev != os.stat("/").st_dev
                       and os.fstat(fd).st_dev == os.fstat(data).st_dev
                       and volume.mount_id(fd) == volume.mount_id(data),
                       "historical scratch mount differs")
            volume.check_mount(table[volume.mount_id(data)], dev, volume.DATA)
            volume.root_owned(volume.DATA, directory=True)
            volume.host_capacity(os.statvfs("/"))
            disk = os.fstatvfs(fd)
            vp.require(disk.f_bavail*disk.f_frsize >= volume.HOST_BYTES+64*1024**2
                       and disk.f_favail >= volume.HOST_INODES+128,
                       "historical scratch reserve insufficient")
        finally:
            os.close(data)
    finally:
        os.close(fd)


@contextmanager
def prepare_candidate(parent):
    """Bounded GET-only preparation by trusted operator; never writes the store.

    The caller must separately approve and transfer the candidate and handoff
    to the dedicated writer. Temporary ZIP and extracted copy are scoped to
    this context; no approval file or persistent grant is created here.
    """
    window = Window()
    receipt = approved_receipt()
    original = receipt["original"]
    start = window.observe()
    parent = Path(parent)
    vp.require(parent.is_absolute() and parent.resolve() == parent and parent.is_dir(),
               "invalid historical scratch parent")
    scratch_preflight(parent)
    with tempfile.TemporaryDirectory(prefix="historical-www-", dir=parent) as tmp:
        tmp = Path(tmp)
        api = github.GitHub(directory=tmp)
        repo = api.get("")
        vp.require(repo.get("id") == REPO_ID and repo.get("full_name") == vp.REPOSITORY
                   and repo.get("private") is False and repo.get("default_branch") == "main",
                   "historical repository differs")
        main = protected_main(api)
        registry = wf.registry(api)
        vp.require(registry[0] == "disabled_manually", "legacy workflow not disabled")
        route = f"actions/artifacts/{ARTIFACT_ID}"
        listed = api.get(route)
        row = {k:original[k] for k in github.TRUST_FIELDS}
        qualified = github.authenticate(api, listed, row, REPO_ID, None, main, start.lower)
        vp.require(canonical(qualified) == canonical(original), "historical metadata differs")
        window.observe()
        raw = api.archive(ARTIFACT_ID, original["archive_size"])
        vp.require(len(raw) == original["archive_size"]
                   and gallery.digest(raw) == original["archive_sha256"], "archive pin differs")
        archive = tmp/"archive.zip"
        archive.write_bytes(raw)
        del raw
        target = tmp/"candidate"
        current = window.observe()
        gallery.extract_bundle(archive, original, target, current.lower)
        archive.unlink()  # only this private temporary archive
        # Count freshness from BEFORE the final provider read, never from
        # the end of potentially delayed branch/registry checks.
        checked = window.observe()
        vp.require(api.get(route) == listed and protected_main(api) == main
                   and wf.registry(api) == registry, "historical qualification changed")
        scratch_preflight(parent)
        current = window.observe()
        vp.require(current.sample_tick-checked.sample_tick <= MAX_HANDOFF_NS,
                   "historical provider observation stale")
        yield target, handoff(receipt, main, window, checked)


def read_approval():
    """Read an explicit root-controlled, short-lived import authorization."""
    fd = clock.open_root(APPROVAL.parent)
    try:
        try:
            os.stat(APPROVAL.name+".next", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise vp.PreviewError("interrupted import authorization")
        def check(f):
            s = clock.root_metadata(f, 0o644, False)
            current = os.stat(APPROVAL.name, dir_fd=fd, follow_symlinks=False)
            vp.require((s.st_dev,s.st_ino)==(current.st_dev,current.st_ino),
                       "import authorization inode changed")
            try:
                os.stat(APPROVAL.name+".next", dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return
            raise vp.PreviewError("interrupted import authorization")
        _, _, raw = vp.read_regular(APPROVAL.name, 4096, dir_fd=fd, collect=True, check_fd=check)
        return vp.load_manifest(raw)
    finally:
        os.close(fd)


def release_sha():
    # The installed release is pinned root-owned code. No user-supplied
    # source SHA, config path or clock for admission.
    path = Path(__file__).resolve().parents[1]
    base = Path("/opt/arena-visual-preview")
    vp.require(path.parent == base/"releases", "historical importer not installed")
    fd = clock.open_root(path)
    try:
        _, _, raw = vp.read_regular("SOURCE_SHA", 64, dir_fd=fd, collect=True,
                    check_fd=lambda f:clock.root_metadata(f, 0o644, False))
        value = raw.decode("ascii").strip()
        vp.require(vp.valid_hex(value, vp.SHA) and raw == (value+"\n").encode()
                   and path.name == value and os.readlink(base/"current") == "releases/"+value,
                   "invalid installed release SHA or current link")
        return value
    finally:
        os.close(fd)


class Admission(Window):
    """Root-approved provider observation, usable only within the same lease."""
    def __init__(self):
        super().__init__()
        self.approval = read_approval()
        self.main = release_sha()
        self.observe()

    def observe(self):
        o = super().observe()
        a = self.approval
        expected = handoff(approved_receipt(), self.main, self, o)
        # checked_tick is the original post-download observation, not now.
        vp.fields(a, set(expected))
        vp.require(vp.positive(a["checked_tick"])
                   and 0 <= o.sample_tick-a["checked_tick"] <= MAX_HANDOFF_NS,
                   "historical approval stale")
        expected["checked_tick"] = a["checked_tick"]
        vp.require(canonical(a) == canonical(expected)
                   and canonical(read_approval()) == canonical(a)
                   and release_sha() == self.main and boot_id() == self.boot,
                   "historical approval or release differs")
        tick = check_current(o, validate_receipt(approved_receipt(), o.lower))
        vp.require(tick-a["checked_tick"] <= MAX_HANDOFF_NS, "historical approval stale")
        return o
