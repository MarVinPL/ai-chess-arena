"""One new interoperability check against exact PR #16 ADM-D.3 source."""
from dataclasses import replace
from hashlib import sha1
import os
from pathlib import Path
import sys
import tempfile
import pytest

reference = os.environ.get("ADM_D3_REFERENCE")
if not reference:
    pytest.skip("External reviewed ADM-D.3 fixture not supplied", allow_module_level=True)

from test_android_admission_entrypoints import IDENT
from build_admission import Adapter, PublishedGate, MAX_AGE_NS

root=Path(reference).resolve(strict=True)
pins={"shared_host_admission.py":"13b0e78322c3b63e52f024651776ebfba6ba3f0f",
      "session_contract.py":"bc52efc2695a78a75ed5534748d82ce14d4d0cc3",
      "test_shared_host_admission.py":"11434305339a8ccbe3c8102765068c09ff4a594e"}
for name,expected in pins.items():
    path=root/name
    raw=path.read_bytes()
    assert path.resolve()==path
    assert sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()==expected
sys.path.insert(0,str(root))
import shared_host_admission as authority
from test_shared_host_admission import Fixture, ARENA, PILOT
assert Path(authority.__file__).resolve().parent==root


def test_committed_parked_binding_and_publication_expiry():
    with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
        f=Fixture(Path(tmp))
        adapter=Adapter(lambda raw:f.authority.handle(ARENA,raw))
        def request(operation,lease=None):
            code,result,replayed=adapter.request(operation,IDENT,adapter.request_id(),lease)
            assert code=="OK" and not replayed
            return result
        reserved=request("reserve")
        reserved=request("checkpoint",reserved)
        running=request("bind_started",reserved)
        def record(lease):
            # Synthetic projection of the actual committed authority state,
            # not a publisher or a source of independent authorization.
            with f.store.transaction() as data:
                active=data["active"]
                o=active["last_observation"]
                assert active["revision"]==lease["revision"]
                assert o["revision"]==active["revision"]-1
                assert active["state"]=="RUNNING"
                return dict(schema=1,identity_sha256=authority.digest(active["identity"]),
                    grant_sha256=authority.digest(active["grant"]),
                    boot_id=active["grant"]["boot_id"],sampled_ns=o["sampled_ns"],
                    valid_until_ns=min(active["grant"]["deadline_ns"],
                        o["sampled_ns"]+MAX_AGE_NS+1,
                        active["last_seen_ns"]+MAX_AGE_NS+1),
                    invocation_id=active["binding"]["invocation_id"],**lease)
        current=record(running)
        gate=PublishedGate(IDENT,reserved["reservation_id"],reserved["fencing_generation"],
            reserved["revision"],current["boot_id"],current["invocation_id"],
            read=lambda _:dict(current),clock=lambda:f.now.monotonic_ns)
        assert gate.check() is True
        assert f.send(PILOT)["code"]=="BUSY"
        f.now=replace(f.now,monotonic_ns=f.now.monotonic_ns+1)
        running=request("checkpoint",running)
        current=record(running)
        assert gate.check() is True
        f.now=replace(f.now,monotonic_ns=current["valid_until_ns"])
        current=record(request("checkpoint",running))
        assert not gate.valid()
        assert not gate.check()
