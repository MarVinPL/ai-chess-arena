"""Simulated UTC/boot and interrupted publication; never set the host clock."""
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch
from datetime import timedelta
import struct
from functools import partial

from tools import visual_preview as vp
from tools import visual_preview_clock as clock
from tools import visual_preview_reader as reader
import test_visual_preview_local_store as fixtures

BOOT_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
BOOT_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
WALL = 1_800_000_000 * clock.NS
TICK = 1000 * clock.NS
ERR = clock.NS
DURATION = 300 * clock.NS

# Existing tests exercise serving grants unless deliberately selecting another scope.
observe = partial(clock.observe, purposes=(clock.SERVING,))
reservation = partial(clock.reservation, purpose=clock.SERVING)
publish_lease = partial(clock.publish, purpose=clock.SERVING)
lease_clock = partial(clock.LeaseClock, purposes=(clock.SERVING,))


def seed(ceiling=WALL-ERR):
    return dict(schema=2, purpose=None, generation=0, status="seed", boot="", tick=0,
                wall=0, error=0, duration=0, ceiling=ceiling)


def sample(delta=0, *, boot=BOOT_A, wall=None, kernel_error=100_000_000):
    return clock.Sample(boot, TICK+delta, WALL+delta if wall is None else wall, kernel_error)


def active():
    return dict(reservation(seed(),sample(),ERR,DURATION), status="active")


class ClockProtocolTests(unittest.TestCase):
    def test_exact_expiry_boot_and_monotonic_rollback(self):
        state=active()
        first=observe(state,sample())
        last=observe(state,sample(DURATION-1))
        self.assertGreater(last.now,first.now)
        self.assertEqual(last.deadline_tick,TICK+DURATION)
        self.assertLessEqual(last.now,clock.EPOCH+timedelta(microseconds=state["ceiling"]//1000))
        for s in (sample(DURATION),sample(-1),sample(boot=BOOT_B),
                  sample(10*clock.NS,wall=WALL),sample(wall=WALL+10*clock.NS),
                  sample(kernel_error=ERR)):
            with self.subTest(s=s),self.assertRaises(vp.PreviewError):
                observe(state,s)

    def test_small_wall_rollback_cannot_lower_effective_time(self):
        state=active()
        a=observe(state,sample(10*clock.NS))
        b=observe(state,sample(11*clock.NS,wall=WALL+10*clock.NS))
        self.assertGreater(b.now,a.now)
        self.assertEqual(b,observe(state,sample(11*clock.NS)))

    def test_reboot_renewal_requires_durable_floor_and_no_overlap(self):
        state=active()
        for boot in (BOOT_A,BOOT_B):
            with self.subTest(boot=boot),self.assertRaises(vp.PreviewError):
                reservation(state,sample(DURATION,boot=boot),ERR,DURATION)
        wall=state["ceiling"]+ERR
        with self.assertRaises(vp.PreviewError):
            reservation(state,sample(1,wall=wall),ERR,DURATION)
        new=reservation(state, sample(1,boot=BOOT_B,wall=wall),ERR,DURATION)
        self.assertEqual(new["generation"],2)
        self.assertGreater(new["ceiling"],state["ceiling"])
        self.assertGreaterEqual(observe(dict(new,status="active"),
            sample(1,boot=BOOT_B,wall=wall)).now,
            clock.EPOCH+timedelta(microseconds=state["ceiling"]//1000))
        for status in ("seed","pending","revoked"):
            value=seed() if status=="seed" else dict(state,status=status)
            with self.assertRaises(vp.PreviewError):observe(value,sample())
        with self.assertRaises(vp.PreviewError):
            reservation(dict(state,status="pending"),sample(DURATION,wall=wall),ERR,DURATION)

    def test_invalid_state_and_kernel_qualification(self):
        for changed in ({"schema":True},{"generation":True},{"ceiling":1},
                        {"duration":DURATION+1},{"duration":True},{"error":clock.MAX_ERROR+1},
                        {"tick":0},{"boot":"bad"},{"status":"unknown"},{"unknown":1}):
            with self.subTest(changed=changed),self.assertRaises(vp.PreviewError):
                clock.validate(dict(active(),**changed))
        for result,maxerror in ((5,0),(1,0),(0,2_000_001),(0,-1)):
            def query(ptr):
                ptr._obj.maxerror=maxerror
                return result
            with self.subTest(result=result,maxerror=maxerror),patch.object(clock,"_kernel_query",return_value=query):
                with self.assertRaises(vp.PreviewError):clock.kernel_error()
        def query(ptr):
            ptr._obj.maxerror=123456
            return 0
        with patch.object(clock,"_kernel_query",return_value=query):
            self.assertEqual(clock.kernel_error(),123456000)

    def test_purpose_is_explicit_and_legacy_state_fails_closed(self):
        for state in (dict(active(),schema=1),
                      {k:v for k,v in active().items() if k!="purpose"},
                      dict(active(),purpose=None),dict(active(),purpose=True),
                      dict(active(),purpose="audit"),dict(seed(),purpose=clock.IMPORT)):
            with self.subTest(state=state),self.assertRaises(vp.PreviewError):
                clock.validate(state)
        for purpose in (None,"",True,"audit",["historical-import"]):
            with self.subTest(purpose=purpose),self.assertRaises(vp.PreviewError):
                clock.reservation(seed(),sample(),ERR,DURATION,purpose=purpose)
        for scope in ((),None,("audit",),[clock.IMPORT],(clock.SERVING,clock.IMPORT)):
            with self.subTest(scope=scope),self.assertRaises(vp.PreviewError):
                clock.LeaseClock(purposes=scope)
        with self.assertRaises(TypeError):clock.LeaseClock()
        with self.assertRaises(TypeError):clock.reservation(seed(),sample(),ERR,DURATION)

    def test_cross_purpose_reservation_preserves_floor_and_fence(self):
        first=dict(clock.reservation(seed(),sample(),ERR,DURATION,purpose=clock.IMPORT),status="active")
        self.assertEqual(clock.observe(first,sample(),purposes=(clock.IMPORT,)).purpose,clock.IMPORT)
        self.assertEqual(clock.observe(first,sample(),purposes=clock.PURPOSES).generation,1)
        with self.assertRaisesRegex(vp.PreviewError,"purpose"):
            clock.observe(first,sample(),purposes=(clock.SERVING,))
        for status in ("active","revoked","pending"):
            state=dict(first,status=status)
            for boot,delta,wall in ((BOOT_A,1,first["ceiling"]+ERR),
                                    (BOOT_B,1,first["ceiling"]+ERR-1)):
                with self.subTest(status=status,boot=boot),self.assertRaises(vp.PreviewError):
                    reservation(state,sample(delta,boot=boot,wall=wall),ERR,DURATION)
        for boot,delta in ((BOOT_A,DURATION),(BOOT_B,1)):
            next_state=reservation(dict(first,status="revoked"),
                sample(delta,boot=boot,wall=first["ceiling"]+ERR),ERR,DURATION)
            self.assertEqual(next_state["purpose"],clock.SERVING)
            self.assertEqual(next_state["generation"],2)
            self.assertGreater(next_state["ceiling"],first["ceiling"])
            obs=observe(dict(next_state,status="active"),sample(delta,boot=boot,wall=first["ceiling"]+ERR))
            self.assertEqual(obs.generation,2)
            with self.assertRaises(vp.PreviewError):
                clock.observe(dict(next_state,status="active"),sample(delta,boot=boot,wall=first["ceiling"]+ERR),purposes=(clock.IMPORT,))

    def test_sample_delay_refused(self):
        with patch.object(clock,"boot_tick",side_effect=[TICK,TICK+clock.MAX_SAMPLE+1]),patch.object(clock,"kernel_error",return_value=1):
            with self.assertRaises(vp.PreviewError):clock.sample_clock()


class PublicationTests(unittest.TestCase):
    # CI runs unprivileged. Exercise real rename/fsync/flock in temporary
    # files; mock only root ownership/actor (real DAC checked separately).
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.path=self.root/clock.STATE
        self.path.write_bytes(clock.encode(seed()))
        self.path.chmod(0o644)
        (self.root/clock.LOCK).touch(mode=0o600)
        p=patch.object(clock,"open_root",side_effect=lambda root:os.open(root,os.O_RDONLY|os.O_DIRECTORY))
        p.start(); self.addCleanup(p.stop)
        def meta(fd,mode,directory):
            s=os.fstat(fd)
            vp.require(stat.S_IMODE(s.st_mode)==mode and (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink==1),"fixture metadata")
            return s
        p=patch.object(clock,"root_metadata",side_effect=meta)
        p.start(); self.addCleanup(p.stop)
        p=patch.object(clock.os,"geteuid",return_value=0)
        p.start(); self.addCleanup(p.stop)

    def publish(self):
        return publish_lease(self.root,sample,ERR,DURATION,synchronized=True)

    def test_publish_restart_read_only_revoke(self):
        self.publish()
        before=self.path.read_bytes()
        first=lease_clock(self.root,lambda:sample(10*clock.NS)).observe()
        second=lease_clock(self.root,lambda:sample(11*clock.NS)).observe()
        self.assertGreater(second.now,first.now)
        self.assertEqual(before,self.path.read_bytes())
        clock.revoke(self.root)
        with self.assertRaises(vp.PreviewError):lease_clock(self.root,sample).observe()
        self.assertEqual(clock.validate(vp.load_manifest(self.path.read_bytes()))["ceiling"],active()["ceiling"])

    def test_missing_corrupt_symlink_and_pending_next_fail_closed(self):
        self.publish()
        original=self.path.read_bytes()
        for content in (b"{",b'{"schema":1,"schema":1}',clock.encode(dict(active(),status="pending"))):
            self.path.write_bytes(content)
            with self.assertRaises((vp.PreviewError,ValueError)):lease_clock(self.root,sample).observe()
        self.path.write_bytes(original)
        (self.root/(clock.STATE+".next")).touch()
        with self.assertRaises(vp.PreviewError):lease_clock(self.root,sample).observe()
        with self.assertRaises(vp.PreviewError):self.publish()
        (self.root/(clock.STATE+".next")).unlink()
        self.path.unlink()
        with self.assertRaises(OSError):lease_clock(self.root,sample).observe()
        with self.assertRaises(OSError):self.publish()
        self.assertFalse(self.path.exists())
        other=self.root/"other"
        other.write_bytes(original)
        self.path.symlink_to(other)
        with self.assertRaises(OSError):lease_clock(self.root,sample).observe()

    def test_pending_fence_durable_before_activation_and_crash(self):
        original=clock.replace_state
        sequence=[]
        def interrupted(fd,state):
            sequence.append(state["status"])
            if state["status"]=="active":
                # Pending must already be on disk before active publication.
                self.assertEqual(vp.load_manifest(self.path.read_bytes())["status"],"pending")
                raise OSError("injected crash")
            original(fd,state)
        with patch.object(clock,"replace_state",side_effect=interrupted):
            with self.assertRaises(OSError):self.publish()
        self.assertEqual(sequence,["pending","active"])
        self.assertEqual(vp.load_manifest(self.path.read_bytes())["ceiling"],active()["ceiling"])
        with self.assertRaises(vp.PreviewError):lease_clock(self.root,sample).observe()
        with self.assertRaises(vp.PreviewError):self.publish()

    def test_failure_during_pending_rename_and_dir_fsync(self):
        real_fsync=os.fsync
        count=0
        def fail(fd):
            nonlocal count
            count+=1
            if count==2:raise OSError("directory sync failure")
            real_fsync(fd)
        with patch.object(clock.os,"fsync",side_effect=fail):
            with self.assertRaises(OSError):self.publish()
        self.assertEqual(vp.load_manifest(self.path.read_bytes())["status"],"pending")
        with self.assertRaises(vp.PreviewError):lease_clock(self.root,sample).observe()

    def test_failure_during_active_file_write_leaves_next_and_pending(self):
        real_fsync=os.fsync
        count=0
        def fail(fd):
            nonlocal count
            count+=1
            if count==3:raise OSError("active file sync failure")
            real_fsync(fd)
        with patch.object(clock.os,"fsync",side_effect=fail):
            with self.assertRaises(OSError):self.publish()
        self.assertEqual(vp.load_manifest(self.path.read_bytes())["status"],"pending")
        self.assertTrue((self.root/(clock.STATE+".next")).exists())
        with self.assertRaises(vp.PreviewError):lease_clock(self.root,sample).observe()

    def test_active_rename_failure_has_prior_durable_fence(self):
        real_fsync=os.fsync
        count=0
        def fail(fd):
            nonlocal count
            count+=1
            if count==4:raise OSError("active directory sync failure")
            real_fsync(fd)
        with patch.object(clock.os,"fsync",side_effect=fail):
            with self.assertRaises(OSError):self.publish()
        # If active rename is visible, the earlier pending fence was already
        # durable. A simulated power-loss fallback to that fence refuses reads.
        visible=vp.load_manifest(self.path.read_bytes())
        self.assertEqual(visible["status"],"active")
        self.assertEqual(visible["ceiling"],active()["ceiling"])
        self.assertGreater(lease_clock(self.root,sample).observe().now,clock.EPOCH)
        self.path.write_bytes(clock.encode(dict(visible,status="pending")))
        with self.assertRaises(vp.PreviewError):lease_clock(self.root,sample).observe()

    def test_unsynced_nonroot_and_missing_lock_do_not_publish(self):
        before=self.path.read_bytes()
        with self.assertRaises(vp.PreviewError):
            publish_lease(self.root,sample,ERR,DURATION,synchronized=False)
        with patch.object(clock.os,"geteuid",return_value=1234):
            with self.assertRaises(vp.PreviewError):self.publish()
        (self.root/clock.LOCK).unlink()
        with self.assertRaises(OSError):self.publish()
        self.assertEqual(before,self.path.read_bytes())

    def test_durable_cross_purpose_publication_and_revocation(self):
        first=clock.publish(self.root,sample,ERR,DURATION,synchronized=True,purpose=clock.IMPORT)
        before=self.path.read_bytes()
        with self.assertRaises(vp.PreviewError):lease_clock(self.root,sample).observe()
        self.assertEqual(clock.LeaseClock(self.root,sample,purposes=clock.PURPOSES).observe().purpose,clock.IMPORT)
        self.assertEqual(before,self.path.read_bytes())
        clock.revoke(self.root)
        revoked=vp.load_manifest(self.path.read_bytes())
        self.assertEqual(revoked,dict(first,status="revoked"))
        with self.assertRaises(vp.PreviewError):self.publish()
        self.assertEqual(vp.load_manifest(self.path.read_bytes()),revoked)
        second_sample=lambda:sample(DURATION,wall=first["ceiling"]+ERR)
        second=publish_lease(self.root,second_sample,ERR,DURATION,synchronized=True)
        self.assertEqual(second["generation"],2)
        self.assertGreater(second["ceiling"],first["ceiling"])
        self.assertEqual(lease_clock(self.root,second_sample).observe().purpose,clock.SERVING)
        with self.assertRaises(vp.PreviewError):
            clock.LeaseClock(self.root,second_sample,purposes=(clock.IMPORT,)).observe()

    def test_legacy_state_is_not_silently_migrated(self):
        legacy={k:v for k,v in dict(active(),schema=1).items() if k!="purpose"}
        self.path.write_bytes(clock.encode(legacy))
        before=self.path.read_bytes()
        for f in (lambda:lease_clock(self.root,sample).observe(),self.publish,lambda:clock.revoke(self.root)):
            with self.assertRaises(vp.PreviewError):f()
            self.assertEqual(self.path.read_bytes(),before)

    def test_read_snapshot_rejects_replaced_state(self):
        self.publish()
        def rotate():
            clock.revoke(self.root)
            return sample()
        with self.assertRaises(vp.PreviewError):lease_clock(self.root,rotate).observe()


class IssuerCLITests(unittest.TestCase):
    def test_explicit_qualification_and_revoke_only(self):
        import contextlib
        import io
        from tools import visual_preview_clock_issue as issue
        with patch.object(clock.os,"geteuid",return_value=0),patch.object(issue.subprocess,"check_output",return_value="yes\n") as sync,patch.object(clock,"publish",return_value={"generation":7}) as publish,patch.object(clock,"revoke") as revoke,contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            with patch.object(issue.sys,"argv",["issue","--seconds","300","--uncertainty-ms","1000","--purpose",clock.SERVING]):
                self.assertEqual(issue.main(),0)
                publish.assert_called_once_with(clock.ROOT,clock.sample_clock,clock.NS,DURATION,synchronized=True,purpose=clock.SERVING)
            with patch.object(issue.sys,"argv",["issue","--revoke"]):
                self.assertEqual(issue.main(),0)
                revoke.assert_called_once_with(clock.ROOT)
            with patch.object(issue.sys,"argv",["issue","--seconds","300","--uncertainty-ms","1000"]):
                self.assertEqual(issue.main(),1)
            with patch.object(issue.sys,"argv",["issue","--revoke","--purpose",clock.IMPORT]):
                self.assertEqual(issue.main(),1)

            self.assertEqual(sync.call_count,1)
            with patch.object(issue.sys,"argv",["issue","--seconds","301","--uncertainty-ms","1000","--purpose",clock.SERVING]):
                self.assertEqual(issue.main(),1)
            with patch.object(issue.sys,"argv",["issue","--revoke","--seconds","1"]):
                self.assertEqual(issue.main(),1)
            with patch.object(clock.os,"geteuid",return_value=1000),patch.object(issue.sys,"argv",["issue","--revoke"]):
                self.assertEqual(issue.main(),1)
            self.assertEqual(revoke.call_count,1)
            self.assertEqual(publish.call_count,1)

class ReaderClockTests(unittest.TestCase):
    setUp=fixtures.LocalStoreTests.setUp
    fixture=fixtures.LocalStoreTests.fixture
    add=fixtures.LocalStoreTests.add
    rehash=fixtures.LocalStoreTests.rehash
    series=fixtures.LocalStoreTests.series

    def test_expired_series_not_resurrected_after_new_reader(self):
        cid=self.add(days=1,protected=True)
        expiry=self.now+timedelta(days=1)
        wall=int(expiry.timestamp())*clock.NS-10*clock.NS
        base=clock.Sample(BOOT_A,TICK,wall,0)
        state=dict(reservation(seed(wall-ERR),base,ERR,DURATION),status="active")
        samples=[clock.Sample(BOOT_A,TICK,wall,0)]
        q=Mock()
        q.observe.side_effect=lambda:observe(state,samples[0])
        path=f"/series/www/{cid}/manifest.json"
        r=reader.Reader(self.store,qualification=q)
        self.assertIsNotNone(r.response(path))
        samples[0]=clock.Sample(BOOT_A,TICK+11*clock.NS,wall+11*clock.NS,0)
        self.assertIsNone(r.response(path))
        samples[0]=clock.Sample(BOOT_A,TICK+12*clock.NS,wall+10*clock.NS,0)
        self.assertIsNone(reader.Reader(self.store,qualification=q).response(path))
        samples[0]=clock.Sample(BOOT_B,TICK,wall,0)
        with self.assertRaises(vp.PreviewError):reader.Reader(self.store,qualification=q).response(path)

    def test_lease_expiry_after_headers_and_absolute_budget(self):
        self.add()
        now=self.now
        q=Mock()
        current=[TICK]
        q.observe.side_effect=lambda:clock.Observation(now,TICK+clock.NS,current[0],now,(clock.SERVING,1,BOOT_A,TICK,WALL,ERR,clock.NS,WALL+ERR+clock.upper_elapsed(clock.NS))) if current[0]<TICK+clock.NS else (_ for _ in ()).throw(vp.PreviewError("expired"))
        r=reader.Reader(self.store,qualification=q)
        response=reader.Response(b"x"*100_000,"image/png",now+timedelta(days=1),q.observe().grant)
        conn=Mock(family=reader.socket.AF_UNIX)
        conn.getsockopt.return_value=struct.pack("3i",5,123,999)
        conn.recv.return_value=f"GET / HTTP/1.1\r\nHost: {reader.HOST}\r\n\r\n".encode()
        def send(data):
            current[0]=TICK+clock.NS
        conn.sendall.side_effect=send
        with patch.object(reader,"boot_tick",side_effect=lambda:current[0]),patch.object(r,"response",return_value=response):
            reader.serve_connection(conn,r,123)
            self.assertEqual(conn.sendall.call_count,1)
        current[0]=TICK
        r.now()
        current[0]+=500_000_000
        with patch.object(reader,"boot_tick",side_effect=lambda:current[0]):
            self.assertAlmostEqual(r.send_budget(now,None),.5)
            self.assertLess(r.send_budget(now,now+timedelta(milliseconds=500)),0)

    def test_reader_refuses_import_lease_at_startup_and_empty_routes(self):
        state=dict(active(),purpose=clock.IMPORT)
        q=Mock()
        q.observe.side_effect=lambda:clock.observe(state,sample(),purposes=clock.PURPOSES)
        r=reader.Reader(self.store,qualification=q)
        with self.assertRaisesRegex(vp.PreviewError,"purpose"):r.now()
        for method in ("GET","HEAD"):
            for path in ("/","/index.html"):
                conn=Mock(family=reader.socket.AF_UNIX)
                conn.getsockopt.return_value=struct.pack("3i",5,123,999)
                conn.recv.return_value=f"{method} {path} HTTP/1.1\r\nHost: {reader.HOST}\r\n\r\n".encode()
                reader.serve_connection(conn,r,123)
                self.assertTrue(conn.sendall.call_args_list[0].args[0].startswith(b"HTTP/1.1 503"))
        # Main constructs a serving-only clock and refuses before listener use.
        import sys
        with patch.object(sys,"argv",["reader"]),patch.object(reader.os,"geteuid",return_value=961),patch.object(reader,"operator_uid",return_value=960),patch.object(reader,"load_access",return_value=Mock(writer_uid=971,reader_uid=961)),patch.object(reader,"Store",return_value=self.store),patch.object(reader,"LeaseClock",return_value=q) as factory,patch.object(reader,"inherited_socket") as listener:
            self.assertEqual(reader.main(),1)
            factory.assert_called_once_with(purposes=(clock.SERVING,))
            listener.assert_not_called()

    def test_response_and_chunk_cannot_switch_grants(self):
        from dataclasses import replace
        self.add()
        first=clock.Observation(self.now,TICK+DURATION,TICK,self.now,
            (clock.SERVING,1,BOOT_A,TICK,WALL,ERR,DURATION,WALL+ERR+clock.upper_elapsed(DURATION)))
        for replacement in (replace(first,grant=(clock.IMPORT,*first.grant[1:])),
                            replace(first,grant=(clock.SERVING,2,*first.grant[2:]))):
            q=Mock()
            q.observe.side_effect=[first,replacement]
            r=reader.Reader(self.store,qualification=q)
            with self.assertRaises(vp.PreviewError):r.response("/")
            # A previously prepared successful body cannot be transmitted under a changed grant.
            q.observe.side_effect=None
            q.observe.return_value=first
            response=reader.Response(b"x"*100_000,"image/png",self.now+timedelta(days=1),first.grant)
            conn=Mock(family=reader.socket.AF_UNIX)
            conn.getsockopt.return_value=struct.pack("3i",5,123,999)
            conn.recv.return_value=f"GET / HTTP/1.1\r\nHost: {reader.HOST}\r\n\r\n".encode()
            conn.sendall.side_effect=lambda data:setattr(q.observe,"return_value",replacement)
            with patch.object(reader,"boot_tick",return_value=TICK),patch.object(r,"response",return_value=response):
                reader.serve_connection(conn,r,123)
            self.assertEqual(conn.sendall.call_count,1)
            self.assertTrue(conn.sendall.call_args.args[0].startswith(b"HTTP/1.1 200"))

    def test_lower_bound_does_not_admit_future_ledger(self):
        self.add()
        q=Mock()
        q.observe.return_value=clock.Observation(self.now+timedelta(seconds=1),
            TICK+clock.NS,TICK,self.now-timedelta(seconds=1),(clock.SERVING,1,BOOT_A,TICK,WALL,ERR,clock.NS,WALL+ERR+clock.upper_elapsed(clock.NS)))
        with self.assertRaises(vp.PreviewError):
            reader.Reader(self.store,qualification=q).response("/")

    def test_missing_qualification_during_empty_html_response(self):
        q=Mock()
        q.observe.side_effect=FileNotFoundError()
        r=reader.Reader(self.store,qualification=q)
        conn=Mock(family=reader.socket.AF_UNIX)
        conn.getsockopt.return_value=struct.pack("3i",5,123,999)
        conn.recv.return_value=f"GET / HTTP/1.1\r\nHost: {reader.HOST}\r\n\r\n".encode()
        reader.serve_connection(conn,r,123)
        self.assertTrue(conn.sendall.call_args_list[0].args[0].startswith(b"HTTP/1.1 503"))


if __name__=="__main__":
    unittest.main()
