"""Source-level pull-in regression model, not a running systemd transaction.

The standard Debian systemd target edges below were observed on the VPS
in #569/6P.3F. After/Requisite/assertions are deliberately not start edges.
Real manager graph and stop/start acceptance are separate deployment gates.
"""
from collections import defaultdict, deque
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "deploy/visual-preview/systemd"
MOUNT = r"var-lib-arena\x2dvisual\x2dpreview.mount"
AUDIT = "arena-visual-preview-audit.service"
TIMER = "arena-visual-preview-audit.timer"
DATA = "data.mount"
READER = "arena-visual-preview-reader.service"
SOCKET = "arena-visual-preview-reader.socket"
PULL = ("Requires", "Wants", "BindsTo", "Upholds")


def directives(path):
    sections = defaultdict(lambda: defaultdict(list))
    section = None
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        key, value = line.split("=", 1)
        if section is None or value.endswith("\\"):
            raise ValueError("unsupported unit syntax in source model")
        if not value:
            sections[section][key].clear()
        else:
            sections[section][key].append(value)
    return sections


def graph(*, legacy_link=False):
    edges = defaultdict(set)
    # Implicit/default target edges on the supported VPS, including the
    # timer's sysinit dependency. This is intentionally a bounded model.
    edges["graphical.target"].add("multi-user.target")
    edges["multi-user.target"].add("basic.target")
    edges["basic.target"].update(("sysinit.target", "timers.target"))
    edges["sysinit.target"].add("local-fs.target")
    edges["local-fs.target"].add(DATA)
    for name in (AUDIT, TIMER, MOUNT, READER, SOCKET):
        unit = directives(ROOT / name)
        if name in (AUDIT, TIMER, READER, SOCKET):
            edges[name].add("sysinit.target")
        for key in PULL:
            for value in unit["Unit"][key]:
                edges[name].update(value.split())
        for value in unit["Install"]["WantedBy"] + unit["Install"]["RequiredBy"]:
            for target in value.split():
                edges[target].add(name)
    if legacy_link:
        edges["local-fs.target"].add(MOUNT)
    return edges


def reachable(edges, start, end):
    pending, seen = deque([start]), set()
    while pending:
        node = pending.popleft()
        if node == end:
            return True
        if node not in seen:
            seen.add(node)
            pending.extend(edges.get(node, ()))
    return False


class PreviewSystemdGraphTests(unittest.TestCase):
    def test_exact_mount_boot_install_and_ordering(self):
        unit = directives(ROOT / MOUNT)
        self.assertEqual(dict(unit["Install"]), {"WantedBy": ["multi-user.target"]})
        self.assertEqual(unit["Unit"]["Requires"], [DATA])
        self.assertEqual(unit["Unit"]["After"], [DATA])
        self.assertEqual(unit["Unit"]["Before"], [AUDIT])
        self.assertEqual(unit["Unit"]["ConditionPathIsMountPoint"], ["/data"])
        self.assertEqual(unit["Mount"]["What"], ["/data/arena-visual-preview-volume/store.ext4"])
        self.assertEqual(unit["Mount"]["Where"], ["/var/lib/arena-visual-preview"])
        self.assertEqual(unit["Mount"]["Type"], ["ext4"])
        self.assertEqual(unit["Mount"]["Options"], ["loop,nodev,nosuid,noexec"])

    def test_audit_has_only_nonactivating_mount_checks(self):
        u = directives(ROOT / AUDIT)["Unit"]
        self.assertEqual(set(" ".join(u["Requisite"]).split()), {DATA, MOUNT})
        self.assertEqual(set(" ".join(u["After"]).split()), {DATA, MOUNT})
        self.assertEqual(u["AssertPathIsMountPoint"], ["/data", "/var/lib/arena-visual-preview"])
        for k in PULL + ("RequiresMountsFor", "WantsMountsFor", "DefaultDependencies"):
            self.assertFalse(u[k], k)

    def test_audit_sandbox_and_timer_unchanged(self):
        a = directives(ROOT / AUDIT)["Service"]
        for key, value in {
            "User": "arena-visual-preview", "Group": "arena-visual-preview",
            "Type": "oneshot", "ProtectSystem": "strict", "ProtectHome": "true",
            "PrivateTmp": "true", "PrivateDevices": "true", "PrivateNetwork": "true",
            "NoNewPrivileges": "true", "RestrictAddressFamilies": "AF_UNIX",
            "ProtectKernelTunables": "true", "ProtectKernelModules": "true",
            "ProtectControlGroups": "true", "RestrictSUIDSGID": "true",
            "MemoryMax": "256M", "CPUQuota": "25%", "TasksMax": "32",
            "TimeoutStartSec": "120s",
            "ExecStart": "/usr/bin/python3 -B -m tools.visual_preview_local_audit --dry-run",
        }.items():
            self.assertEqual(a[key], [value], key)
        for key in ("ReadWritePaths", "ExecStartPre", "ExecStartPost", "AmbientCapabilities"):
            self.assertFalse(a[key], key)
        self.assertIn("CapabilityBoundingSet=\n", (ROOT / AUDIT).read_text())
        timer = directives(ROOT / TIMER)
        self.assertEqual(timer["Timer"]["Unit"], [AUDIT])
        self.assertEqual(timer["Timer"]["OnCalendar"], ["*:0/5"])
        self.assertEqual(timer["Timer"]["Persistent"], ["true"])
        for key in PULL + ("RequiresMountsFor", "WantsMountsFor", "DefaultDependencies"):
            self.assertFalse(timer["Unit"][key], key)

    def test_boot_paths_and_no_dedicated_mount_pull_in(self):
        g = graph()
        for start in ("graphical.target", "multi-user.target"):
            with self.subTest(start=start):
                self.assertTrue(reachable(g, start, MOUNT))
                self.assertTrue(reachable(g, start, DATA))
        for start in (AUDIT, TIMER, READER, SOCKET, "sysinit.target", "basic.target"):
            with self.subTest(start=start):
                self.assertFalse(reachable(g, start, MOUNT))
                # Global data.mount still belongs to local-fs.target.
                self.assertTrue(reachable(g, start, DATA))

    def test_old_link_regression_and_timer_trigger(self):
        g = graph(legacy_link=True)
        for start in (AUDIT, TIMER):
            self.assertTrue(reachable(g, start, MOUNT))
        # Expiration starts the audit; model that edge separately.
        g = graph()
        g[TIMER].add(AUDIT)
        self.assertFalse(reachable(g, TIMER, MOUNT))
        g[SOCKET].add(READER)
        self.assertFalse(reachable(g, SOCKET, MOUNT))

    def test_no_extra_mount_or_automount_units(self):
        self.assertEqual({p.name for p in ROOT.iterdir()}, {MOUNT, AUDIT, TIMER, READER, SOCKET})


if __name__ == "__main__":
    unittest.main()
