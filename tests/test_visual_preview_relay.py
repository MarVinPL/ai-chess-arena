"""Offline restricted transport and loopback client tests."""
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, MagicMock, patch

from tools import visual_preview as vp
from tools import visual_preview_client as client
from tools import visual_preview_reader as reader
from tools import visual_preview_relay as relay

ROOT = Path(__file__).resolve().parents[1]
LOGIN = ROOT/"deploy/visual-preview/ssh/arena-preview-login"
TEMPLATE = ROOT/"deploy/visual-preview/ssh/operator.conf"


def request(path="/", method="GET", fields=""):
    return f"{method} {path} HTTP/1.1\r\nHost: {reader.HOST}\r\n{fields}\r\n".encode()


class RelayTests(unittest.TestCase):
    def test_strict_request_and_canonicalization(self):
        for method in ("GET","HEAD"):
            m,data=relay.request_bytes(request(method=method,fields="User-Agent: fixture\r\n"))
            self.assertEqual(m,method)
            self.assertNotIn(b"User-Agent",data)
            self.assertIn(b"Connection: close\r\n",data)
        for raw in (request("/../x"),request("/.state/ledger.json"),
                    request("/series/www/not-a-uuid/test.png"),
                    request(method="POST"), request(method="CONNECT"),
                    request(fields="Host: other\r\n"),
                    request(fields="Origin: https://untrusted\r\n"),
                    request(fields="Transfer-Encoding: chunked\r\n"),
                    request(fields="Range: bytes=0-5\r\n"),
                    request()+request(),request()+b"x",
                    request(fields="X-Test: "+"x"*8192+"\r\n")):
            with self.subTest(raw=raw[:90]):
                with self.assertRaises(reader.BadRequest):relay.request_bytes(raw)

    def test_eof_required_and_no_socket_on_bad_request(self):
        a,b=os.pipe()
        try:
            os.write(b,request())
            with patch.object(relay,"connect_gallery") as connect, patch.object(reader,"HEADER_SECONDS",.03):
                with self.assertRaises(TimeoutError):relay.relay(a,1)
                connect.assert_not_called()
        finally:os.close(a);os.close(b)
        a,b=os.pipe()
        os.write(b,request()+b"body");os.close(b)
        try:
            with patch.object(relay,"connect_gallery") as connect:
                with self.assertRaises(reader.BadRequest):relay.relay(a,1)
                connect.assert_not_called()
        finally:os.close(a)

    def test_operator_identity_separate_from_storage(self):
        from types import SimpleNamespace
        accounts={reader.OPERATOR:SimpleNamespace(pw_uid=1234,pw_gid=1235),
                  "arena-visual-preview":SimpleNamespace(pw_uid=1236,pw_gid=1237),
                  "arena-visual-preview-reader":SimpleNamespace(pw_uid=1238,pw_gid=1239)}
        with patch.object(reader,"operator_uid",return_value=1234) as pin, patch.object(relay.pwd,"getpwnam",side_effect=accounts.__getitem__), patch.object(os,"getuid",return_value=1234), patch.object(os,"geteuid",return_value=1234), patch.object(os,"getgid",return_value=1235), patch.object(os,"getegid",return_value=1235), patch.object(os,"getgroups",return_value=[1235]), patch.object(os,"getgrouplist",return_value=[1235]):
            self.assertEqual(relay.operator_actor(),1234)
            pin.assert_called_once_with(relay=True)
            with patch.object(os,"getgroups",return_value=[1235,1237]):
                with self.assertRaises(vp.PreviewError):relay.operator_actor()
            with patch.object(os,"getuid",return_value=0):
                with self.assertRaises(vp.PreviewError):relay.operator_actor()
            accounts["arena-visual-preview-reader"].pw_gid=1235
            with self.assertRaises(vp.PreviewError):relay.operator_actor()

    def test_relay_oversize_response_and_closed_client(self):
        a,b=os.pipe()
        os.close(a)
        try:
            with self.assertRaises(OSError):relay.write_fd(b,b"x",time.monotonic()+1)
        finally:os.close(b)
        s=MagicMock()
        s.__enter__.return_value=s
        s.recv.return_value=b"12345"
        r,w=os.pipe()
        os.write(w,request());os.close(w)
        try:
            with patch.object(relay,"connect_gallery",return_value=s),patch.object(relay,"MAX_WIRE",4),patch.object(relay,"write_fd") as output:
                with self.assertRaises(vp.PreviewError):relay.relay(r,1)
                output.assert_not_called()
        finally:os.close(r)

    def test_lock_denies_missing_or_incorrect_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"missing"
            with patch.object(relay,"LOCK_PATH",p):
                with self.assertRaises((vp.PreviewError,OSError)):
                    with relay.session_lock(os.getgid()):self.fail("unsafe lock")

    def test_fixed_socket_and_peer_credential_denials(self):
        for creds in ((1,0,0),(2,0,0),(1,123,0),(1,0,123)):
            s=Mock()
            s.getsockopt.return_value=struct.pack("3i",*creds)
            with patch.object(relay.socket,"socket",return_value=s) as create:
                if creds==(1,0,0):
                    self.assertIs(relay.connect_gallery(time.monotonic()+1),s)
                else:
                    with self.assertRaises(vp.PreviewError):relay.connect_gallery(time.monotonic()+1)
                    s.close.assert_called_once()
                create.assert_called_once_with(socket.AF_UNIX,socket.SOCK_STREAM)
                s.connect.assert_called_once_with(str(reader.SOCKET_PATH))

    def test_real_socketpair_relay_stream(self):
        a,b=socket.socketpair()
        r,w=os.pipe()
        os.write(w,request());os.close(w)
        out_r,out_w=os.pipe()
        expected=reader.header_bytes(200,reader.Response(b"ok","text/plain; charset=utf-8"))+b"ok"
        def server():
            with b:
                data=bytearray()
                while True:
                    part=b.recv(4096)
                    if not part:break
                    data.extend(part)
                self.assertEqual(bytes(data),relay.request_bytes(request())[1])
                b.sendall(expected)
        t=threading.Thread(target=server)
        t.start()
        try:
            with patch.object(relay,"connect_gallery",return_value=a):
                relay.relay(r,out_w)
            os.close(out_w);out_w=None
            self.assertEqual(os.read(out_r,4096),expected)
        finally:
            os.close(r);os.close(out_r)
            if out_w is not None:os.close(out_w)
            t.join(2)
        self.assertFalse(t.is_alive())

    def test_login_gate_refuses_shell_command_subsystem_and_missing_marker(self):
        for args,original in (([],None),(["-c",relay.TOKEN],None),
                              (["-c","id"],relay.TOKEN),
                              (["-c",relay.TOKEN],"sftp"),
                              (["-c",relay.TOKEN,"extra"],relay.TOKEN)):
            env={"SSH_ORIGINAL_COMMAND":original} if original is not None else {}
            p=subprocess.run([sys.executable,"-I",str(LOGIN),*args],env=env,
                             stdin=subprocess.DEVNULL,capture_output=True,timeout=3)
            self.assertNotEqual(p.returncode,0)
            self.assertEqual(p.stdout,b"")

    def test_template_closes_command_and_forwarding(self):
        text=TEMPLATE.read_text()
        for directive in ("Match User arena-preview-operator",
                          "ForceCommand "+relay.TOKEN,"AuthenticationMethods publickey",
                          "PasswordAuthentication no","KbdInteractiveAuthentication no",
                          "DisableForwarding yes","AllowTcpForwarding no","AllowStreamLocalForwarding no",
                          "AllowAgentForwarding no","X11Forwarding no","PermitTunnel no",
                          "PermitTTY no","PermitUserRC no","MaxSessions 1",
                          "AuthorizedKeysCommand none","TrustedUserCAKeys none"):
            self.assertIn(directive,text)
        self.assertTrue(text.rstrip().endswith("Match all"))
        self.assertEqual(client.LOCAL,("127.0.0.1",18790))

    def test_ssh_arguments_are_fixed_and_host_key_pinned(self):
        with tempfile.TemporaryDirectory() as d:
            k=Path(d)/"key";k.touch()
            h=Path(d)/"known_hosts";h.touch()
            argv=client.ssh_args("example.invalid",2222,str(k),str(h),sys.executable)
            self.assertEqual(argv[-3:],["--",reader.OPERATOR+"@example.invalid",relay.TOKEN])
            self.assertIn("StrictHostKeyChecking=yes",argv)
            self.assertIn("ClearAllForwardings=yes",argv)
            self.assertIn("UserKnownHostsFile="+str(h),argv)
            self.assertNotIn("-L",argv)
            self.assertNotIn("-R",argv)
            for host in ("-oProxyCommand=x","user@example.invalid","example.invalid command","a/b"):
                with self.assertRaises(ValueError):client.ssh_args(host,22,str(k),str(h),sys.executable)

    def test_response_headers_exact_bounded_no_cache(self):
        response=reader.Response(b"abc","image/png")
        raw=reader.header_bytes(200,response)[:-4]
        self.assertEqual(client.response_head(raw,"GET"),3)
        self.assertEqual(client.response_head(raw,"HEAD"),0)
        for bad in (raw.replace(b"no-store",b"public"),
                    raw+b"\r\nSet-Cookie: x=y",
                    raw.replace(b"Content-Length: 3",b"Content-Length: 999999999"),
                    raw.replace(b"image/png",b"application/octet-stream"),
                    raw.replace(b"Connection: close",b"Connection: keep-alive")):
            with self.assertRaises(ValueError):client.response_head(bad,"GET")

    def test_local_client_real_pipes_and_refuses_other_requests(self):
        for method in ("GET","HEAD"):
            payload=reader.header_bytes(200,reader.Response(b"abc","image/png"))+(b"abc" if method=="GET" else b"")
            fake=[sys.executable,"-c",
                  "import sys; assert sys.stdin.buffer.read().startswith("+repr(method.encode())+"); sys.stdout.buffer.write("+repr(payload)+")"]
            a,b=socket.socketpair()
            with a,b:
                a.sendall(request(method=method))
                self.assertTrue(client.handle(b,fake))
                self.assertEqual(a.recv(4096),payload)
        a,b=socket.socketpair()
        with a,b,patch.object(client.subprocess,"Popen") as start:
            a.sendall(request("/.state/ledger.json"))
            self.assertFalse(client.handle(b,["not started"]))
            start.assert_not_called()

    def test_local_client_does_not_append_error_or_forward_extra(self):
        header=reader.header_bytes(200,reader.Response(b"abc","image/png"))
        for payload in (header+b"ab",header+b"abcd",b"bad"):
            fake=[sys.executable,"-c","import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write("+repr(payload)+")"]
            a,b=socket.socketpair()
            with a,b:
                a.sendall(request())
                self.assertFalse(client.handle(b,fake))
                b.shutdown(socket.SHUT_WR)
                data=a.recv(4096)
                self.assertNotIn(b"abcd",data)
                self.assertLessEqual(data.count(b"HTTP/1.1"),1)


if __name__=="__main__":
    unittest.main()
