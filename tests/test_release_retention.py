"""Issue #583: real bounded directory inspection, synthetic fixtures only."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path

import pytest

from tools import release_retention as r


def sha(n):
    return f"{n:040x}"


def manifest(n):
    return {"schema": 1, "source_sha": sha(n), "tree_sha": sha(n+100),
            **{k: "a"*64 for k in r.MANIFEST_FIELDS if k.endswith("_sha256")}}


def add(base, n):
    p = base / "releases" / sha(n)
    p.mkdir(mode=0o755)
    (p / r.MANIFEST).write_text(json.dumps(manifest(n)), encoding="utf-8")
    (p / r.MANIFEST).chmod(0o644)
    return p


@pytest.fixture
def base(tmp_path):
    p = tmp_path / "arena"
    p.mkdir(mode=0o755)
    (p / "releases").mkdir(mode=0o755)
    return p


def fill(base, n):
    for i in range(1, n+1):
        add(base, i)


def q(inv, protected=(), **kw):
    args = dict(inventory_sha256=inv.digest,
                newest_first=tuple(sorted((e.name for e in inv.entries if e.kind=="release"), reverse=True)),
                protected_releases=protected, manifests_verified=True,
                consumers_complete=True, protection_complete=True, writers_excluded=True)
    args.update(kw)
    return r.Qualification(**args)


def no_authority(result):
    assert result["mode"] == "dry-run"
    assert not result["deletion_authorized"]
    assert not result["materialization_authorized"]
    assert not result["reservation_created"]


def blocked(result, reason):
    no_authority(result)
    assert not result["planning_ready"] and not result["candidates"]
    assert reason in result["blocked_reasons"]


@pytest.mark.parametrize("n", range(6))
@pytest.mark.parametrize("retain", [3,4,5])
def test_count_and_policy(base, n, retain):
    fill(base,n)
    inv = r.scan(str(base))
    result = r.plan(inv,q(inv),retain=retain)
    no_authority(result)
    assert result["planning_ready"]
    assert result["observed_slots"] == n
    assert result["observed_below_hard_limit"] == (n<5)
    assert result["candidates"] == [sha(i) for i in range(1,max(n-retain,0)+1)]
    assert len(result["keep"]) == min(n,retain)


def test_current_previous_and_pins_protected(base):
    fill(base,5)
    (base/"current").symlink_to("releases/"+sha(1))
    (base/"previous").symlink_to(str(base/"releases"/sha(2)))
    inv=r.scan(str(base))
    result=r.plan(inv,q(inv,(sha(3),)))
    assert result["protected"]==[sha(1),sha(2),sha(3)]
    assert result["candidates"]==[sha(4),sha(5)]
    no_authority(result)


def test_staging_counts_even_without_manifest_and_never_candidate(base):
    fill(base,4)
    name=".staging-"+sha(5)+"-"+"b"*32
    (base/"releases"/name).mkdir(mode=0o755)
    inv=r.scan(str(base))
    result=r.plan(inv,q(inv,(sha(1),sha(2),sha(3))))
    assert result["observed_slots"]==5
    assert name in result["protected"] and name in result["keep"]
    assert result["retention_target_unmet"]
    assert result["candidates"]==[sha(4)]


def test_overflow_is_manual_reconciliation(base):
    fill(base,6)
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"hard_limit_exceeded")


@pytest.mark.parametrize("name",["unknown","legacy","", ".staging-bad"])
def test_unknown_entries_held(base,name):
    fill(base,4)
    if not name:
        name="not-a-release"
    (base/"releases"/name).mkdir()
    inv=r.scan(str(base))
    result=r.plan(inv,q(inv))
    blocked(result,"unknown_entries")
    assert name in result["protected"] and result["observed_slots"]==5


@pytest.mark.parametrize("kind",["symlink","file","fifo"])
def test_release_named_non_directory_never_followed(base,kind):
    p=base/"releases"/sha(1)
    if kind=="symlink":
        p.symlink_to("/nonexistent")
    elif kind=="file":
        p.write_text("not a release")
    else:
        os.mkfifo(p)
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"unknown_entries")


@pytest.mark.parametrize("target",["../outside", "releases/../outside", "releases/"+sha(99),
                                    "/tmp/releases/"+sha(1),"releases/"+sha(1)+"/",
                                    "releases//"+sha(1)])
def test_bad_selectors_never_followed(base,target):
    add(base,1)
    (base/"current").symlink_to(target)
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"invalid_selector")


def test_regular_selector_refused(base):
    add(base,1)
    (base/"previous").write_text("releases/"+sha(1))
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"invalid_selector")


def test_duplicate_selector_target_refused(base):
    add(base,1)
    for name in ("current","previous"):
        (base/name).symlink_to("releases/"+sha(1))
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"duplicate_selector_target")


@pytest.mark.parametrize("case",["missing","malformed","duplicate","unknown-field","bool-schema",
                                "wrong-sha","zero-digest","oversize","symlink","fifo","hardlink","writable"])
def test_manifest_unqualified(base,case):
    p=add(base,1)/r.MANIFEST
    doc=manifest(1)
    if case=="missing":
        p.unlink()
    elif case=="malformed":
        p.write_text("{")
    elif case=="duplicate":
        p.write_text(json.dumps(doc)[:-1]+',"schema":1}')
    elif case=="unknown-field":
        p.write_text(json.dumps(dict(doc,extra=True)))
    elif case=="bool-schema":
        p.write_text(json.dumps(dict(doc,schema=True)))
    elif case=="wrong-sha":
        p.write_text(json.dumps(dict(doc,source_sha=sha(2))))
    elif case=="zero-digest":
        p.write_text(json.dumps(dict(doc,inventory_sha256="0"*64)))
    elif case=="oversize":
        p.write_bytes(b"x"*(r.MAX_MANIFEST+1))
    elif case=="symlink":
        p.unlink()
        p.symlink_to("/nonexistent")
    elif case=="fifo":
        p.unlink()
        os.mkfifo(p)
    elif case=="hardlink":
        os.link(p,base/"other")
    else:
        p.chmod(0o666)
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"unknown_entries")


def test_bind_mount_even_same_device_refused(base,monkeypatch):
    p=add(base,1)
    ino=p.stat().st_ino
    mount=r._mount_id
    monkeypatch.setattr(r,"_mount_id",lambda fd: mount(fd)+1 if os.fstat(fd).st_ino==ino else mount(fd))
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"unknown_entries")


def test_manifest_bind_mount_refused(base,monkeypatch):
    p=add(base,1)/r.MANIFEST
    ino=p.stat().st_ino
    mount=r._mount_id
    monkeypatch.setattr(r,"_mount_id",lambda fd: mount(fd)+1 if os.fstat(fd).st_ino==ino else mount(fd))
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"unknown_entries")


@pytest.mark.parametrize("case",["missing-base","missing-releases","symlink-base","symlink-releases",
                                "writable-base","writable-releases","noncanonical"])
def test_bad_roots_fail_closed(base,case):
    target=str(base)
    if case=="missing-base":
        target=str(base/"absent")
    elif case=="missing-releases":
        (base/"releases").rmdir()
    elif case=="symlink-base":
        alias=base.parent/"alias"
        alias.symlink_to(base)
        target=str(alias)
    elif case=="symlink-releases":
        (base/"releases").rmdir()
        (base/"releases").symlink_to(base.parent)
    elif case=="writable-base":
        base.chmod(0o777)
    elif case=="writable-releases":
        (base/"releases").chmod(0o777)
    else:
        target+="/."
    with pytest.raises(r.InventoryError):
        r.scan(target)


def test_bounded_top_level_inventory(base):
    for i in range(r.MAX_ENTRIES+1):
        (base/"releases"/f"unknown-{i}").mkdir()
    with pytest.raises(r.InventoryError):
        r.scan(str(base))


def test_changed_inventory_during_scan(base,monkeypatch):
    add(base,1)
    original=r._entries
    calls=0
    def race(fd):
        nonlocal calls
        calls+=1
        if calls==2:
            add(base,2)
        return original(fd)
    monkeypatch.setattr(r,"_entries",race)
    with pytest.raises(r.InventoryError):
        r.scan(str(base))


def test_manifest_race_rechecked(base,monkeypatch):
    p=add(base,1)/r.MANIFEST
    original=r._entry
    calls=0
    def race(*args):
        nonlocal calls
        calls+=1
        if calls==2:
            p.write_text(json.dumps(dict(manifest(1),runtime_sha256="b"*64)))
        return original(*args)
    monkeypatch.setattr(r,"_entry",race)
    with pytest.raises(r.InventoryError):
        r.scan(str(base))


@pytest.mark.parametrize("changes",[
    {"manifests_verified":False},{"consumers_complete":False},{"protection_complete":False},
    {"writers_excluded":False},{"writers_excluded":1},{"inventory_sha256":"a"*64},
    {"newest_first":()},{"newest_first":(sha(1),sha(1),sha(3),sha(4))},
    {"protected_releases":(sha(99),)},{"protected_releases":(sha(1),sha(1))},
])
def test_incomplete_qualification_no_candidates(base,changes):
    fill(base,4)
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv,**changes)),"missing_or_changed_qualification")


def test_unqualified_or_stale_snapshot(base):
    fill(base,4)
    inv=r.scan(str(base))
    blocked(r.plan(inv),"missing_or_changed_qualification")
    old=q(inv)
    (base/"current").symlink_to("releases/"+sha(1))
    new=r.scan(str(base))
    blocked(r.plan(new,old),"missing_or_changed_qualification")


@pytest.mark.parametrize("retain",[True,2,6,3.0,None,"3"])
def test_invalid_retention(base,retain):
    with pytest.raises(r.InventoryError):
        r.plan(r.scan(str(base)),retain=retain)


def test_invalid_inventory_shape_no_candidate(base):
    add(base,1)
    inv=r.scan(str(base))
    with pytest.raises(r.InventoryError):
        r.plan(replace(inv,entries=(replace(inv.entries[0],name="../outside"),)))
    with pytest.raises(r.InventoryError):
        r.plan(replace(inv,entries=inv.entries*2))


def test_no_recursive_reads_no_writes(base,monkeypatch):
    p=add(base,1)
    nested=p/"nested"
    nested.mkdir()
    (nested/"do-not-open").symlink_to("/nonexistent")
    (nested/"pipe").touch()
    before={str(x.relative_to(base)): (x.lstat().st_ino,x.lstat().st_mode,
                     x.lstat().st_size,x.lstat().st_mtime_ns,x.lstat().st_ctime_ns)
            for x in base.rglob("*")}
    inv=r.scan(str(base))
    assert inv.entries[0].manifest_sha256==hashlib.sha256((p/r.MANIFEST).read_bytes()).hexdigest()
    no_authority(r.plan(inv,q(inv)))
    after={str(x.relative_to(base)): (x.lstat().st_ino,x.lstat().st_mode,
                    x.lstat().st_size,x.lstat().st_mtime_ns,x.lstat().st_ctime_ns)
           for x in base.rglob("*")}
    assert before==after


def test_cli_readonly_no_user_claimed_qualification(base,capsys):
    fill(base,4)
    assert r.main(["--base",str(base)])==0
    result=json.loads(capsys.readouterr().out)
    blocked(result["plan"],"missing_or_changed_qualification")
    assert result["plan"]["observed_slots"]==4
    assert r.main(["--base",str(base/"absent")])==2
    blocked(json.loads(capsys.readouterr().err),"incomplete_or_unsafe_inventory")

def test_retention_uses_reviewed_publication_order_not_sha_or_mtime(base):
    fill(base,5)
    inv=r.scan(str(base))
    result=r.plan(inv,q(inv,newest_first=(sha(1),sha(3),sha(2),sha(5),sha(4))))
    assert result["keep"]==[sha(1),sha(2),sha(3)]
    assert result["candidates"]==[sha(4),sha(5)]


def test_staging_same_sha_counts_separately_and_writable_stage_blocks(base):
    add(base,1)
    for token in ("a"*32,"b"*32):
        (base/"releases"/(".staging-"+sha(1)+"-"+token)).mkdir(mode=0o755)
    inv=r.scan(str(base))
    assert r.plan(inv,q(inv))["observed_slots"]==3
    stage=base/"releases"/(".staging-"+sha(1)+"-"+"a"*32)
    stage.chmod(0o775)
    inv=r.scan(str(base))
    blocked(r.plan(inv,q(inv)),"unknown_entries")


def test_symlink_ancestor_is_not_followed(base):
    alias=base.parent.parent/"alias-to-parent"
    alias.symlink_to(base.parent)
    with pytest.raises(r.InventoryError):
        r.scan(str(alias/base.name))


def test_root_mount_crossing_refused(base,monkeypatch):
    ino=(base/"releases").stat().st_ino
    mount=r._mount_id
    monkeypatch.setattr(r,"_mount_id",lambda fd: mount(fd)+1 if os.fstat(fd).st_ino==ino else mount(fd))
    with pytest.raises(r.InventoryError):
        r.scan(str(base))


def test_selector_changes_during_scan(base,monkeypatch):
    fill(base,2)
    (base/"current").symlink_to("releases/"+sha(1))
    original=r._entries
    calls=0
    def race(fd):
        nonlocal calls
        calls+=1
        if calls==2:
            (base/"current").unlink()
            (base/"current").symlink_to("releases/"+sha(2))
        return original(fd)
    monkeypatch.setattr(r,"_entries",race)
    with pytest.raises(r.InventoryError):
        r.scan(str(base))


def test_no_mutating_api():
    import ast
    tree=ast.parse(Path(r.__file__).read_text())
    forbidden={"unlink","rmdir","mkdir","makedirs","remove","rename","replace","rmtree",
               "chmod","chown","symlink","link","write","fsync","system","exec","Popen"}
    # Ignore string replacements? No mutation functions exist in scanner.
    assert not any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
                   and isinstance(n.func.value,ast.Name)
                   and n.func.value.id in {"os","shutil","subprocess"}
                   and n.func.attr in forbidden for n in ast.walk(tree))
