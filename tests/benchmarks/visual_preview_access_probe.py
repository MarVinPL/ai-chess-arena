"""Opt-in real DAC probe for disposable numeric UIDs, not service activation."""
import errno
import os
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.visual_preview_access import Access, ACCESS, acl_bytes
from tools.visual_preview_access_migration import transition
from tools.visual_preview_local_store import Store
from tools.visual_preview_reader import Reader
from tools.visual_preview import PreviewError

def main():
    mode, raw = sys.argv[1:3]
    root=Path(raw)
    assert root.resolve()==root and root.parent.parent==Path("/data/development/arena-visual-preview-bench")
    assert root.parent.name.startswith("6p4d4.") and root.name=="acl-fixture"
    access=Access(2000594,2000595,2000592,2000593)
    p=root/"store"
    if mode=="writer":
        access.actor(write=True)
        assert not list(root.iterdir())
        p.mkdir(mode=0o700)
        legacy=Store(p)
        legacy.initialize_synthetic()
        transition(legacy,access)
        split=Store(p,access=access)
        assert split.dry_run()["inventory_complete"]
        print("WRITER_MIGRATION_READY",flush=True)
        time.sleep(25)
        return
    if mode=="reader":
        access.actor()
        s=Store(p,access=access)
        assert Reader(s).response("/").body
        for path,flags in ((p/"index.html",os.O_WRONLY),(p/".state/ledger.json",os.O_RDWR),
                           (p/"unexpected",os.O_WRONLY|os.O_CREAT|os.O_EXCL)):
            try:
                f=os.open(path,flags,0o600)
            except PermissionError:pass
            else:
                os.close(f)
                raise AssertionError("unexpected DAC write")
        try:os.chmod(p/"index.html",0o600)
        except PermissionError:pass
        else:raise AssertionError("unexpected chmod")
        try:s.recover_synthetic()
        except PreviewError:pass
        else:raise AssertionError("reader admitted write transaction")
        pid=int(sys.argv[3])
        # Only the test peer created by the caller; metadata, no file reads.
        peer=Path("/proc")/str(pid)
        assert peer.exists()
        try:os.stat(peer/"root")
        except PermissionError:pass
        else:raise AssertionError("unexpected cross-UID root metadata")
        print("READER_DAC_AND_CROSS_UID_PASS",flush=True)
        return
    if mode=="outsider":
        assert os.geteuid()==2000596 and os.getegid()==2000597
        try:os.open(p/"index.html",os.O_RDONLY)
        except PermissionError:pass
        else:raise AssertionError("outsider can read")
        print("OUTSIDER_DAC_DENIED",flush=True)
        return
    raise AssertionError("wrong mode")

if __name__=="__main__":
    main()
