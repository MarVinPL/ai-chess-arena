"""ET01–ET12: virtual-root fixture tests, no real archive or storage admission."""
from dataclasses import replace
import hashlib
import json
import unittest
from unittest import mock
from scripts import static_staging_controller as s
from scripts import static_staging_fixture_adapter as a
from scripts import hosted_disk_admission as h
from tests.test_static_staging_controller import fixture, file, directory, link

def make(item="fixture-one", data=b"abcd", rows=None, blob=None):
    rows = [directory("root"), dict(file("root/data", len(data)),
            sha256=hashlib.sha256(data).hexdigest()), link("root/link", "data")] if rows is None else rows
    blob = json.dumps({"root/data":data.hex()}, sort_keys=True).encode() if blob is None else blob
    p, m = fixture(item, rows, blob)
    return p, m, blob

class FixtureTests(unittest.TestCase):
    def setup_adapter(self, specs=None, store=None):
        specs = [make(), make("fixture-two", b"xyz")] if specs is None else specs
        manifests = {p.item:m for p,m,b in specs}
        with mock.patch.object(s,"pins",return_value=tuple(p for p,m,b in specs)):
            ledger = s.StaticStagingLedger(manifests)
        store = a.FixtureStore() if store is None else store
        return a.FixtureAdapter(ledger, manifests, store), specs

    def stage(self, x, spec):
        p,m,b = spec
        x.begin(p.item,b)
        for e in x.ledger._trees[x.ledger.index]:
            x.write_entry(e.path)
        x.verify_tree()
        x.release()

    def test_ET01_identity_order_phase(self):
        for item, blob in [("fixture-two",None),("fixture-one",b"bad"),("fixture-one",b"")]:
            x, specs = self.setup_adapter()
            with self.assertRaises(s.Refused):
                x.begin(item, specs[0][2] if blob is None else blob)
            self.assertEqual(x.store.mutations,0)
            self.assertEqual(x.phase,"FAILED")
            with self.assertRaises(s.Refused):x.begin(specs[0][0].item,specs[0][2])
        x, _ = self.setup_adapter()
        with self.assertRaises(s.Refused):x.write_entry("root")
        self.assertEqual(x.store.mutations,0)
        x, specs = self.setup_adapter()
        x.begin(specs[0][0].item,specs[0][2])
        before=x.store.mutations
        with self.assertRaises(s.Refused):x.write_entry("root/data")
        self.assertEqual(x.store.mutations,before)

    def test_ET02_content_and_manifest(self):
        row = dict(file("root/data",4),sha256=hashlib.sha256(b"abcd").hexdigest())
        for blob in (b'{"root/data":"78787878"}', b'{"root/data":"61626364","extra":""}',
                     b'{"root/data":"61626364","root/data":"61626364"}'):
            x, specs = self.setup_adapter([make(rows=[directory("root"),row],blob=blob)])
            with self.assertRaises(s.Refused):x.begin(specs[0][0].item,blob)
            self.assertEqual(x.store.mutations,0)
        with self.assertRaises(s.Refused):
            self.setup_adapter([make(rows=[directory("root"),file("root/data",4)])])
        p,m,b = make()
        with mock.patch.object(s,"pins",return_value=(p,)):
            ledger=s.StaticStagingLedger({p.item:m})
        with self.assertRaises(s.Refused):
            a.FixtureAdapter(ledger,{p.item:m+b"\n"},a.FixtureStore())

    def test_ET03_exclusivity_and_identity(self):
        x,specs=self.setup_adapter()
        with self.assertRaises(s.Refused):self.setup_adapter(store=x.store)
        for index in range(4):
            x,specs=self.setup_adapter()
            old=x.store.identity
            x.store.identity=old[:index]+("drift",)+old[index+1:]
            with self.assertRaises(s.Refused):x.begin(specs[0][0].item,specs[0][2])
            self.assertEqual(x.phase,"UNCERTAIN")
            self.assertEqual(x.store.mutations,0)
        x,specs=self.setup_adapter()
        x.begin(specs[0][0].item,specs[0][2])
        x.write_entry("root")
        x.store.nodes[(specs[0][0].item,"root")]=(s.Entry("root","file",420,1),b"x")
        before=x.store.mutations
        with self.assertRaises(s.Refused):x.write_entry("root/data")
        self.assertEqual(x.store.mutations,before)

    def test_ET04_types_links_modes(self):
        for rows in ([directory("root",None)], [file("../outside")],
                     [directory("root"),link("root/l","../../outside")],
                     [dict(file("root"),kind="device")],
                     [directory("root"),link("root/l","l"),file("root/l/f")]):
            store=a.FixtureStore()
            with self.assertRaises(s.Refused):self.setup_adapter([make(rows=rows)],store)
            self.assertEqual(store.unrelated,b"unrelated sentinel")
            self.assertEqual(store.mutations,0)
        store=a.FixtureStore()
        with self.assertRaises(s.Refused):
            self.setup_adapter([make(rows=[dict(directory("root",None),implicit=True)])],store)
        self.assertEqual(store.mutations,0)
        x,specs=self.setup_adapter()
        self.stage(x,specs[0])
        self.assertEqual(x.store.nodes[("fixture-one","root/link")][1],b"")
        self.assertEqual(x.store.unrelated,b"unrelated sentinel")

    def test_ET05_budget_precharge(self):
        for field in ("BYTE_CAP","ENTRY_CAP"):
            x,specs=self.setup_adapter()
            x.begin(specs[0][0].item,specs[0][2])
            current=(x.ledger.bytes,x.ledger.entries,x.store.mutations)
            with mock.patch.object(s,field,current[0 if field=="BYTE_CAP" else 1]):
                with self.assertRaises(s.Refused):x.write_entry("root")
            self.assertEqual((x.ledger.bytes,x.ledger.entries,x.store.mutations),current)
            self.assertEqual(x.phase,"FAILED")

    def test_ET06_operational_always_hold(self):
        for evidence in (None,{},{"physical_quota":True,"external_bytes":0},
                         a.Observation(("x",),1,100_000_000_000,1000000,0,0)):
            with self.assertRaises(s.Refused):a.refuse_operational_admission(evidence)
        for attr in ("external_bytes","external_inodes","inodes"):
            x,specs=self.setup_adapter()
            setattr(x.store,attr,None)
            with self.assertRaises(s.Refused):x.begin(specs[0][0].item,specs[0][2])
            self.assertEqual(x.store.mutations,0)
        x,specs=self.setup_adapter()
        x.begin(specs[0][0].item,specs[0][2])
        stale=a.Observation(x.identity,x.sequence,20_000_000_000,100000)
        with mock.patch.object(x.store,"observe",return_value=stale):
            with self.assertRaises(s.Refused):x.write_entry("root")
        self.assertEqual(x.phase,"UNCERTAIN")

    def test_ET07_drift_single_device(self):
        x,specs=self.setup_adapter()
        x.begin(specs[0][0].item,specs[0][2])
        x.store.free=s.RESERVE
        before=x.store.mutations
        with self.assertRaises(s.Refused):x.write_entry("root")
        self.assertEqual(x.store.mutations,before)
        self.assertEqual(x.phase,"FAILED")
        # Both artifacts are charged in one ledger, never separate free-space pools.
        x,specs=self.setup_adapter()
        self.stage(x,specs[0])
        before=x.ledger.bytes
        x.begin(specs[1][0].item,specs[1][2])
        self.assertEqual(x.ledger.bytes,before+s.rounded(specs[1][0].archive_bytes,4096))

    def test_ET08_partial_and_exception(self):
        for partial in (True,False):
            x,specs=self.setup_adapter()
            x.begin(specs[0][0].item,specs[0][2])
            x.write_entry("root")
            before=x.ledger.bytes
            if partial:
                x.store.short_write=True
                with self.assertRaises(s.Refused):x.write_entry("root/data")
                self.assertEqual(x.store.nodes[("fixture-one","root/data")][1],b"ab")
            else:
                with mock.patch.object(x.store,"put",side_effect=OSError("fixture")):
                    with self.assertRaises(s.Refused):x.write_entry("root/data")
            self.assertEqual(x.ledger.bytes,before+4096)
            self.assertEqual(x.phase,"UNCERTAIN")
            with self.assertRaises(s.Refused):x.release()
            with self.assertRaises(s.Refused):x.begin(specs[1][0].item,specs[1][2])

    def test_ET09_interruption_release_and_receipt(self):
        x,specs=self.setup_adapter()
        with self.assertRaises(s.Refused):x.interrupt()
        with self.assertRaises(s.Refused):x.finalize()
        self.assertEqual(x.phase,"UNCERTAIN")
        x,specs=self.setup_adapter()
        p,m,b=specs[0]
        x.begin(p.item,b)
        for e in x.ledger._trees[0]:x.write_entry(e.path)
        x.verify_tree()
        x.store.release_confirmed=False
        before=x.ledger.bytes
        with self.assertRaises(s.Refused):x.release()
        self.assertIn(p.item,x.store.archives)
        self.assertEqual(x.ledger.bytes,before)
        self.assertEqual(x.phase,"UNCERTAIN")

    def test_ET10_cleanup_preserves_failure(self):
        x,specs=self.setup_adapter()
        x.begin(specs[0][0].item,specs[0][2])
        with self.assertRaises(s.Refused):x.interrupt()
        charge=x.ledger.bytes
        x.cleanup()
        self.assertEqual(x.phase,"UNCERTAIN")
        self.assertEqual(x.ledger.bytes,charge)
        self.assertEqual(x.store.unrelated,b"unrelated sentinel")
        self.assertFalse(x.store.archives)
        with self.assertRaises(s.Refused):x.finalize()
        x,specs=self.setup_adapter()
        x.begin(specs[0][0].item,specs[0][2])
        x.store.owner=object()
        with self.assertRaises(s.Refused):x.cleanup()
        self.assertTrue(x.store.archives)
        x,specs=self.setup_adapter()
        x.begin(specs[0][0].item,specs[0][2])
        with self.assertRaises(s.Refused):x.interrupt()
        key=("unexpected","sentinel")
        x.store.nodes[key]=(s.Entry("sentinel","file",420,1),b"x")
        with self.assertRaises(s.Refused):x.cleanup()
        self.assertIn(key,x.store.nodes)
        self.assertTrue(x.store.archives)

    def test_ET11_model_equivalence_and_no_real_pins(self):
        x,specs=self.setup_adapter()
        with mock.patch.object(s,"pins",return_value=tuple(p for p,m,b in specs)):
            expected=s.model({p.item:m for p,m,b in specs})
        for spec in specs:self.stage(x,spec)
        r=x.finalize()
        self.assertEqual(r["result"],"FIXTURE_ONLY")
        self.assertIsNone(r["physical_receipt"])
        for k in expected:
            if k!="result":self.assertEqual(r[k],expected[k])
        self.assertEqual(r["fixture_entries"],6)
        self.assertEqual(r["fixture_artifacts"],tuple((p.item,p.archive_sha256,p.manifest_sha256) for p,m,b in specs))
        self.assertEqual(r["fixture_generation"],1)
        self.assertEqual(r["fixture_identity"],x.identity)
        self.assertEqual(r["fixture_observation_sequence"],x.sequence)
        self.assertEqual(x.phase,"FINALIZED")
        x.cleanup()
        self.assertEqual(x.store.unrelated,b"unrelated sentinel")
        self.assertFalse(x.store.nodes)
        p,m,b=make()
        p=replace(p,url="https://dl.google.com/example.zip")
        with self.assertRaises(s.Refused):self.setup_adapter([(p,m,b)])

    def test_ET12_HOLD_limits(self):
        self.assertEqual(h.QUALIFIED_PROFILES,{"20261129.29.1": {"setup": {"sdk": (6_000_000_000, 65_000)}, "bootstrap": {"sdk": (6_000_000_000, 65_000)}}})
        self.assertEqual((s.RESERVE,s.BOOTSTRAP,s.SNAPSHOT),(10000000000,16000000000,1000000000))
        self.assertEqual((s.BYTE_CAP,s.ENTRY_CAP),(6000000000,65000))
        self.assertEqual(len(s.pins()),16)
        with self.assertRaises(s.Refused):a.refuse_operational_admission({"fixture":"PASS"})
