"""Bounded offline tests of the redacted legacy comparison only."""
from pathlib import Path
import pytest
from tools import systemd_effective_contract as c

# Independently stated fixture: not copied from validator dictionaries.
BASE = b"""Type=simple
Restart=on-failure
RestartUSec=5s
TimeoutStartUSec=1min 30s
TimeoutStopUSec=30s
MainPID=1234
UMask=0077
WorkingDirectory=/home/debian/ai-chess-arena-live-755cfbd
StandardOutput=journal
StandardError=journal
User=debian
Group=debian
ReadWritePaths=/var/lib/ai-chess-arena/managed-models /var/lib/ai-chess-arena
ReadOnlyPaths=/home/debian/ai-agent/bin/llamafile
InaccessiblePaths=/home/debian/ai-agent/models
PrivateTmp=yes
PrivateDevices=yes
ProtectClock=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectHome=read-only
ProtectSystem=full
NoNewPrivileges=yes
SystemCallArchitectures=native
LockPersonality=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RuntimeDirectoryMode=0755
RuntimeDirectory=
RestrictRealtime=yes
RestrictSUIDSGID=yes
BindPaths=
BindReadOnlyPaths=
ProtectHostname=yes
KillMode=control-group
KillSignal=15
RequiresMountsFor=/home/debian/ai-chess-arena-live-755cfbd
ActiveState=active
FragmentPath=/etc/systemd/system/ai-chess-arena.service
DropInPaths=/etc/systemd/system/ai-chess-arena.service.d/90-consolidated.conf /etc/systemd/system/ai-chess-arena.service.d/95-release-755cfbd.conf
UnitFileState=enabled
NeedDaemonReload=no
EnvironmentFiles=/etc/ai-chess-arena/auth.env (ignore_errors=no)
AmbientCapabilities=
"""


def change(key,value):
    prefix=key.encode()+b"="
    return b"\n".join(prefix+value.encode() if line.startswith(prefix) else line
                       for line in BASE.split(b"\n"))


def test_matches_but_never_authorizes():
    ans=c.compare_snapshot(BASE)
    assert ans.matches_observed_legacy and ans.mismatched_properties==()
    assert not ans.deployment_authorized and not ans.execution_authorized


@pytest.mark.parametrize("key,value",[
    ("User","root"),("Group","root"),("ProtectHome","no"),
    ("ProtectSystem","no"),("NoNewPrivileges","no"),("PrivateTmp","no"),
    ("PrivateDevices","no"),("ProtectKernelTunables","no"),
    ("ProtectKernelModules","no"),("ProtectKernelLogs","no"),
    ("ProtectControlGroups","no"),("ProtectClock","no"),("ProtectHostname","no"),
    ("RestrictSUIDSGID","no"),("LockPersonality","no"),("RestrictRealtime","no"),
    ("SystemCallArchitectures",""),("UMask","0022"),
    ("ReadWritePaths","/home/debian"),("ReadOnlyPaths",""),
    ("InaccessiblePaths",""),("BindPaths","/home/debian"),
    ("BindReadOnlyPaths","/tmp"),("RestrictAddressFamilies","AF_INET AF_PACKET"),
    ("AmbientCapabilities","cap_sys_admin"),("KillMode","process"),
    ("KillSignal","9"),("TimeoutStopUSec","1960s"),
    ("Restart","always"),("RestartUSec","0"),("TimeoutStartUSec","infinity"),
    ("WorkingDirectory","/opt/ai-chess-arena/current"),
    ("RequiresMountsFor",c.LEGACY_CODE+" /data"),
    ("RuntimeDirectory","ai-chess-arena-api"),("RuntimeDirectoryMode","0750"),
    ("EnvironmentFiles","/tmp/unapproved (ignore_errors=yes)"),
    ("DropInPaths"," ".join(reversed(c.DROPINS))),
    ("FragmentPath","/tmp/arena.service"),("NeedDaemonReload","yes"),
    ("UnitFileState","disabled"),("ActiveState","inactive"),
    ("MainPID","0"),("MainPID","-1"),("MainPID","2147483648"),
    ("ReadWritePaths",c.DATA+" "+c.DATA),
])
def test_drift(key,value):
    ans=c.compare_snapshot(change(key,value))
    assert not ans.matches_observed_legacy
    assert ans.mismatched_properties==(key,)
    assert not ans.execution_authorized and not ans.deployment_authorized


@pytest.mark.parametrize("raw",[
    BASE+b"Environment=synthetic-secret\n",
    BASE+b"LoadCredential=synthetic-secret\n",
    BASE+b"User=debian\n",BASE.replace(b"User=debian\n",b""),
    BASE[:-1],BASE+b"\n",BASE+b"\x00",BASE.replace(b"\n",b"\r\n"),
    BASE+b"x"*c.MAX_BYTES,b"",BASE.decode(),
])
def test_bad_input_never_echoes_values(raw):
    with pytest.raises(c.InvalidSnapshot) as exc:
        c.compare_snapshot(raw)
    assert "synthetic-secret" not in str(exc.value)


def test_order_independent_sets_but_not_dropins():
    assert c.compare_snapshot(change("RestrictAddressFamilies","AF_UNIX AF_INET AF_INET6")).matches_observed_legacy
    assert c.compare_snapshot(change("ReadWritePaths",c.DATA+" "+c.DATA+"/managed-models")).matches_observed_legacy
    assert c.compare_snapshot(change("MainPID","2")).matches_observed_legacy


def test_existing_source_template_remains_legacy_not_effective():
    root=Path(__file__).resolve().parents[1]
    unit=(root/"deploy/systemd/ai-chess-arena.service").read_text()
    assert "TimeoutStopSec=1960s" in unit
    assert "RuntimeDirectory=ai-chess-arena-api" in unit
    assert "BindPaths=/home/debian/ai-chess-arena" in unit
    assert "ReadWritePaths=/home/debian/ai-chess-arena" in unit
    assert "WorkingDirectory=/home/debian/ai-chess-arena\n" in unit
