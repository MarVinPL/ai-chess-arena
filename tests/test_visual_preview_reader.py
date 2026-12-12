"""Private reader synthetic/offline tests. No real data or service activation."""
import hashlib
import os
import socket
import struct
import threading
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

from tools import visual_preview as vp
from tools import visual_preview_reader as reader
from tools.visual_preview_local_store import Store
import test_visual_preview_local_store as fixtures
from test_visual_preview_systemd_graph import directives, ROOT, READER, SOCKET, MOUNT, DATA


def request(path="/", method="GET", extra=""):
    return f"{method} {path} HTTP/1.1\r\nHost: {reader.HOST}\r\n{extra}".rstrip("\r\n").encode()


class ReaderTests(unittest.TestCase):
    # Reuse existing verified synthetic fixture construction without inheriting tests.
    setUp = fixtures.LocalStoreTests.setUp
    fixture = fixtures.LocalStoreTests.fixture
    add = fixtures.LocalStoreTests.add
    rehash = fixtures.LocalStoreTests.rehash
    series = fixtures.LocalStoreTests.series

    def snapshot(self):
        return {str(p.relative_to(self.path)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.path.rglob("*") if p.is_file()}

    def wire(self, r, payload, authorized=True):
        a,b = socket.socketpair()
        result=[]
        def handler():
            with b:
                reader.serve_connection(b,r,os.getuid() if authorized else os.getuid()+1)
        with a:
            a.settimeout(5)
            t=threading.Thread(target=handler)
            t.start()
            try:
                a.sendall(payload+b"\r\n\r\n")
                while True:
                    try:
                        chunk=a.recv(65536)
                    except ConnectionResetError:
                        break
                    if not chunk:break
                    result.append(chunk)
            except BrokenPipeError:
                pass
            finally:
                t.join(6)
            self.assertFalse(t.is_alive())
        return b"".join(result)

    def test_parser_valid_and_rejects_bad_requests(self):
        self.assertEqual(reader.parse_request(request()),("GET","/"))
        self.assertEqual(reader.parse_request(request(method="HEAD")),("HEAD","/"))
        for raw in (
            request("/../secret"), request("/series/%2e%2e/a"),request("//host"),
            request("/?x=1"),request("/#x"),request("/a\\b"),
            request(extra="Host: other"),request(extra="Origin: https://other.example"),
            request(extra="Sec-Fetch-Site: cross-site"),request(extra="Range: bytes=0-1"),
            request(extra="Content-Length: 1"),request(extra="Transfer-Encoding: chunked"),
            request(extra="Upgrade: websocket"),request(extra="X-Forwarded-For: 127.0.0.1"),
            request(extra="X-Test: a\nbad"),request(extra="X-Test: "+("x"*8192)),
            request(extra="\r\n".join(f"X-{i}: x" for i in range(33))),
        ):
            with self.subTest(raw=raw[:90]):
                with self.assertRaises(reader.BadRequest):reader.parse_request(raw)
        with self.assertRaises(reader.MethodNotAllowed):reader.parse_request(request(method="DELETE"))

    def test_peer_exact_uid_and_non_unix_refused(self):
        a,b = socket.socketpair()
        with a,b:
            self.assertEqual(reader.peer_allowed(a,os.getuid()),os.getuid()>0)
            self.assertFalse(reader.peer_allowed(a,os.getuid()+1))
            self.assertFalse(reader.peer_allowed(a,0))
        c=Mock(family=socket.AF_INET)
        self.assertFalse(reader.peer_allowed(c,123))
        c.family=socket.AF_UNIX
        c.getsockopt.return_value=struct.pack("3i",5,123,999)
        self.assertTrue(reader.peer_allowed(c,123))
        self.assertFalse(reader.peer_allowed(c,124))

    def test_gallery_and_files_are_read_only(self):
        cid=self.add()
        r=reader.Reader(self.store)
        before=self.snapshot()
        result=r.response("/")
        self.assertIn(b"TEST SYNTETYCZNY",result.body)
        self.assertIn(cid.encode(),result.body)
        path=self.series(cid)
        for f in path.iterdir():
            response=r.response(f"/series/www/{cid}/{f.name}")
            if f.name=="receipt.json":self.assertIsNone(response)
            else:self.assertEqual(response.body,f.read_bytes())
        for p in ("/.state/ledger.json","/.staging","/series","/series/android/"+cid+"/manifest.json",
                  "/series/www/"+cid+"/unknown.png","/series/www/../manifest.json"):
            self.assertIsNone(r.response(p))
        self.assertEqual(before,self.snapshot())

    def test_expiry_boundary_and_protected_never_served(self):
        cid=self.add(days=1,protected=True)
        other=self.add("android",days=7)
        r=reader.Reader(self.store)
        self.now+=timedelta(days=1)
        before=self.snapshot()
        html=r.response("/").body
        self.assertNotIn(cid.encode(),html)
        self.assertIn(other.encode(),html)
        for f in self.series(cid).iterdir():
            self.assertIsNone(r.response(f"/series/www/{cid}/{f.name}"))
        self.assertEqual(before,self.snapshot())

    def test_clock_rollback_and_expiry_during_read(self):
        cid=self.add(days=1)
        r=reader.Reader(self.store)
        self.now+=timedelta(hours=1)
        r.response("/")
        self.now-=timedelta(minutes=1)
        with self.assertRaisesRegex(vp.PreviewError,"rollback"):r.response("/")
        self.now+=timedelta(hours=1)
        r=reader.Reader(self.store)
        original=self.store._inventory
        def delayed(*args):
            result=original(*args)
            self.now+=timedelta(days=1)
            return result
        with patch.object(self.store,"_inventory",side_effect=delayed):
            self.assertIsNone(r.response(f"/series/www/{cid}/manifest.json"))

    def test_corruption_unknown_staging_and_lock_fail_closed(self):
        cid=self.add()
        image=next(self.series(cid).glob("*.png"))
        data=image.read_bytes()
        r=reader.Reader(self.store)
        image.write_bytes(data+b"x")
        with self.assertRaises(vp.PreviewError):r.response("/")
        image.write_bytes(data)
        extra=self.path/".staging"/"unknown"
        extra.mkdir(mode=0o700)
        with self.assertRaises(vp.PreviewError):r.response("/")
        extra.rmdir()
        with self.store._locked():
            with self.assertRaises(vp.PreviewError):r.response("/")
        self.assertIsNotNone(r.response("/"))

    def test_warm_cache_rehashes_all_current_png_and_audit_is_cold(self):
        cid=self.add()
        r=reader.Reader(self.store)
        with patch.object(vp,"png_dimensions",wraps=vp.png_dimensions) as decode:
            r.response("/")
            cold=decode.call_count
            self.assertGreater(cold,0)
            with patch.object(vp,"read_regular",wraps=vp.read_regular) as read:
                r.response("/")
                self.assertEqual(decode.call_count,cold)
                self.assertEqual(sum(call.args[0].endswith(".png") for call in read.call_args_list
                                     if isinstance(call.args[0],str)),12)
            self.store.dry_run()
            self.assertGreater(decode.call_count,cold)
        image=next(self.series(cid).glob("*.png"))
        before=image.stat()
        content=image.read_bytes()
        image.write_bytes(content[:-1]+bytes([content[-1]^1]))
        os.utime(image,ns=(before.st_atime_ns,before.st_mtime_ns))
        self.assertEqual(image.stat().st_size,before.st_size)
        self.assertEqual(image.stat().st_mtime_ns,before.st_mtime_ns)
        with self.assertRaises(vp.PreviewError):r.response("/")
        image.write_bytes(content)
        self.assertIsNotNone(r.response("/"))
        self.now+=timedelta(days=7)
        self.assertIsNone(r.response(f"/series/www/{cid}/{image.name}"))

    def test_new_series_requires_new_structural_proof(self):
        r=reader.Reader(self.store)
        cid=self.add("android")
        r.response("/")
        # Add a new valid independently pinned candidate with different pixels.
        path,receipt=self.fixture("android")
        import json
        from test_visual_preview import png
        m=json.loads((path/"manifest.json").read_bytes())
        image=m["images"][0]
        data=png(8,6,raw=(bytes([0])+bytes([11])*24)*6)
        (path/image["path"]).write_bytes(data)
        image.update(size=len(data),sha256=hashlib.sha256(data).hexdigest())
        (path/"manifest.json").write_bytes(fixtures.store.encode(m))
        self.rehash(path)
        receipt["manifest_sha256"]=hashlib.sha256((path/"manifest.json").read_bytes()).hexdigest()
        self.store.commit_synthetic(path,receipt)
        with patch.object(vp,"png_dimensions",wraps=vp.png_dimensions) as decode:
            self.assertIn(receipt["capture"]["capture_id"].encode(),r.response("/").body)
            self.assertEqual(decode.call_count,1)
            r.response("/")
            self.assertEqual(decode.call_count,1)

    def test_response_buffer_rechecked_after_inventory(self):
        cid=self.add()
        f=self.series(cid)/"manifest.json"
        original=self.store._inventory
        def tamper(*args):
            value=original(*args)
            f.write_bytes(f.read_bytes()+b" ")
            return value
        with patch.object(self.store,"_inventory",side_effect=tamper):
            with self.assertRaisesRegex(vp.PreviewError,"response bytes"):
                reader.Reader(self.store).response(f"/series/www/{cid}/manifest.json")

    def test_wire_security_headers_head_and_unauthorized(self):
        if os.getuid()==0:self.skipTest("non-root UNIX peer test")
        r=reader.Reader(self.store)
        with patch.object(r,"response",wraps=r.response) as access:
            self.assertEqual(self.wire(r,request(),False),b"")
            access.assert_not_called()
        raw=self.wire(r,request())
        self.assertTrue(raw.startswith(b"HTTP/1.1 200"))
        self.assertIn(b"Cache-Control: no-store",raw)
        self.assertIn(b"frame-ancestors 'none'",raw)
        self.assertIn(b"X-Content-Type-Options: nosniff",raw)
        self.assertEqual(self.wire(r,request(method="HEAD")).split(b"\r\n\r\n",1)[1],b"")
        self.assertTrue(self.wire(r,request("/.state/ledger.json")).startswith(b"HTTP/1.1 404"))
        self.assertTrue(self.wire(r,request(method="POST")).startswith(b"HTTP/1.1 405"))
        self.assertTrue(self.wire(r,request(extra="Origin: https://bad")).startswith(b"HTTP/1.1 400"))
        (self.path/".staging"/"partial").mkdir(mode=0o700)
        self.assertTrue(self.wire(r,request()).startswith(b"HTTP/1.1 503"))

    def test_maximum_series_inventory(self):
        for p in ("www","android"):
            for _ in range(5):self.add(p)
        before=self.snapshot()
        result=reader.Reader(self.store).response("/")
        self.assertEqual(result.body.count(b"<section hidden data-series="),10)
        self.assertEqual(before,self.snapshot())

    def test_missing_mount_policy_refusal(self):
        policy=Mock()
        policy.verify.side_effect=vp.PreviewError("mount mismatch")
        with self.assertRaises(vp.PreviewError):
            reader.Reader(Store(self.path,clock=lambda:self.now,volume_policy=policy)).response("/")

    def test_expiry_during_transfer_aborts_before_next_chunk(self):
        cid=self.add(days=1)
        r=reader.Reader(self.store)
        path=f"/series/www/{cid}/manifest.json"
        response=r.response(path)
        # A controlled send fixture advances the wall time after the headers.
        conn=Mock(family=socket.AF_UNIX)
        conn.getsockopt.return_value=struct.pack("3i",5,123,999)
        conn.recv.return_value=request(path)+b"\r\n\r\n"
        def send(data):
            self.now+=timedelta(days=1)
        conn.sendall.side_effect=send
        with patch.object(r,"response",return_value=response):
            reader.serve_connection(conn,r,123)
        self.assertEqual(conn.sendall.call_count,1)
        self.assertTrue(conn.sendall.call_args.args[0].startswith(b"HTTP/1.1 200"))
        self.assertNotIn(response.body,conn.sendall.call_args.args[0])

    def test_slow_header_and_body_framing(self):
        conn=Mock()
        conn.recv.return_value=b""
        with self.assertRaises(reader.BadRequest):reader.read_request(conn,reader.time.monotonic()+1)
        conn.recv.return_value=request()+b"\r\n\r\nbody"
        with self.assertRaises(reader.BadRequest):reader.read_request(conn,reader.time.monotonic()+1)
        with self.assertRaises(reader.BadRequest):reader.read_request(conn,reader.time.monotonic()-1)

    def test_startup_requires_systemd_fd_and_explicit_operator(self):
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(vp.PreviewError):reader.inherited_socket()
        with patch.object(reader,"root_owned",side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):reader.operator_uid()

    def test_monotonic_clock_guard_after_idle(self):
        r=reader.Reader(self.store)
        with patch.object(reader.time,"monotonic",side_effect=[100,110]):
            r.now()
            self.now+=timedelta(seconds=1)
            with self.assertRaisesRegex(vp.PreviewError,"rollback"):r.now()

    def test_corrupted_sums_and_unsafe_links(self):
        cid=self.add()
        bundle=self.series(cid)
        sums=bundle/"SHA256SUMS"
        old=sums.read_bytes()
        sums.write_bytes(old+b"extra")
        with self.assertRaises(vp.PreviewError):reader.Reader(self.store).response("/")
        sums.write_bytes(old)
        image=next(bundle.glob("*.png"))
        alias=self.root/"alias.png"
        os.link(image,alias)
        with self.assertRaises(vp.PreviewError):reader.Reader(self.store).response("/")
        alias.unlink()
        self.assertIsNotNone(reader.Reader(self.store).response("/"))
        image.rename(alias)
        image.symlink_to(alias)
        with self.assertRaises(vp.PreviewError):reader.Reader(self.store).response("/")

    def test_uid_pin_and_socket_metadata(self):
        import stat
        from types import SimpleNamespace
        cfg={"schema":1,"operator_uid":1234,"operator_gid":1235}
        parent=SimpleNamespace(st_gid=1235,st_mode=stat.S_IFDIR|0o751)
        conf=SimpleNamespace(st_mode=stat.S_IFREG|0o644)
        sock=SimpleNamespace(st_uid=0,st_gid=1235,st_mode=stat.S_IFSOCK|0o660)
        def owned(path,**kw):
            return parent if path==reader.SOCKET_PATH.parent else conf
        def account(name):
            return SimpleNamespace(pw_uid={"debian":1000,"caddy":995,reader.OPERATOR:1234}[name],
                                   pw_gid=1235)
        with patch.object(reader,"root_owned",side_effect=owned), \
             patch.object(reader.vp,"read_regular",return_value=(0,"",b"{}")), \
             patch.object(reader.vp,"load_manifest",return_value=cfg), \
             patch.object(reader.pwd,"getpwnam",side_effect=account), \
             patch.object(reader.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=1235)), \
             patch.object(type(reader.SOCKET_PATH),"lstat",return_value=sock):
            self.assertEqual(reader.operator_uid(),1234)
            sock.st_mode=stat.S_IFSOCK|0o666
            with self.assertRaises(vp.PreviewError):reader.operator_uid()
            sock.st_mode=stat.S_IFSOCK|0o660
            cfg["operator_uid"]=1000
            with self.assertRaises(vp.PreviewError):reader.operator_uid()

    def test_source_units_socket_only_and_readonly(self):
        u=directives(ROOT/READER)
        self.assertEqual(set(" ".join(u["Unit"]["Requisite"]).split()),{MOUNT,DATA})
        self.assertEqual(u["Unit"]["AssertPathIsMountPoint"],["/data","/var/lib/arena-visual-preview"])
        for k in ("Requires","Wants","BindsTo","Upholds","RequiresMountsFor","WantsMountsFor"):
            self.assertFalse(u["Unit"][k])
        for k,v in {"ProtectSystem":"strict","PrivateNetwork":"true","PrivateDevices":"true",
                    "NoNewPrivileges":"true","RestrictAddressFamilies":"AF_UNIX",
                    "MemoryMax":"256M","CPUQuota":"25%","TasksMax":"32"}.items():
            self.assertEqual(u["Service"][k],[v])
        self.assertFalse(u["Service"]["ReadWritePaths"])
        s=directives(ROOT/SOCKET)
        self.assertEqual(s["Socket"]["ListenStream"],[str(reader.SOCKET_PATH)])
        self.assertEqual(s["Socket"]["SocketMode"],["0660"])
        self.assertEqual(s["Socket"]["SocketGroup"],[reader.OPERATOR])
        self.assertEqual(s["Socket"]["Accept"],["no"])
        self.assertFalse(s["Unit"]["RequiresMountsFor"])


if __name__=="__main__":
    unittest.main()
