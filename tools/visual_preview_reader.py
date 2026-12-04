"""Private preview reader; systemd AF_UNIX activation only.

The root-owned configuration and trusted writer are trust boundaries.
No bind(), writes to the store, producer, recovery, or retention transport.
"""
from __future__ import annotations

import grp
import hmac
import os
import pwd
import re
import signal
import socket
import stat
import struct
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_local as local
from tools import visual_preview_historical as historical
from tools.visual_preview_local_store import Store, MAX_INDEX, utcnow
from tools.visual_preview_access import load_access
from tools.visual_preview_clock import LeaseClock, boot_tick, NS, SERVING
from tools.visual_preview_volume import DedicatedVolume, STORE, root_owned

SOCKET_PATH = Path("/run/arena-visual-preview-reader/gallery.sock")
CONFIG = Path("/etc/arena-visual-preview/reader.json")
OPERATOR = "arena-preview-operator"
HOST = "127.0.0.1:18790"
MAX_HEADERS = 8192
MAX_FIELDS = 32
REQUEST_SECONDS = 30
HEADER_SECONDS = 3
SEND_SECONDS = 5
TOKEN = re.compile(r"[!#$&'*+.^_a-zA-Z0-9|-]+")
ROUTE = re.compile(r"/series/(www|android)/([^/]+)/([A-Za-z0-9_.-]+)")
STATUSES = {200:"OK",400:"Bad Request",404:"Not Found",405:"Method Not Allowed",
            503:"Service Unavailable"}


class BadRequest(Exception):
    pass


class MethodNotAllowed(BadRequest):
    pass


class RequestTimeout(Exception):
    pass


@dataclass(frozen=True)
class Response:
    body: bytes
    content_type: str
    expiry: datetime | None = None
    grant: tuple | None = None


def read_request(conn, deadline):
    raw = bytearray()
    while b"\r\n\r\n" not in raw:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or len(raw) >= MAX_HEADERS:
            raise BadRequest()
        conn.settimeout(remaining)
        chunk = conn.recv(min(1024, MAX_HEADERS-len(raw)))
        if not chunk:
            raise BadRequest()
        raw.extend(chunk)
    header, rest = bytes(raw).split(b"\r\n\r\n", 1)
    if rest:
        raise BadRequest()
    return parse_request(header)


def parse_request(header):
    if len(header) > MAX_HEADERS or any(c < 32 and c not in (13,10) or c > 126 for c in header):
        raise BadRequest()
    lines = header.decode("ascii").split("\r\n")
    if any("\r" in line or "\n" in line for line in lines):
        raise BadRequest()
    if len(lines) > MAX_FIELDS+1:
        raise BadRequest()
    parts = lines[0].split(" ")
    if len(parts) != 3 or parts[2] != "HTTP/1.1":
        raise BadRequest()
    method, path, _ = parts
    if not TOKEN.fullmatch(method):
        raise BadRequest()
    if not re.fullmatch(r"/[A-Za-z0-9/_.-]*", path) or len(path) > 256:
        raise BadRequest()
    if "//" in path or any(p in (".","..") for p in path.split("/")):
        raise BadRequest()
    fields = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if not sep or not TOKEN.fullmatch(key) or key.lower() in fields:
            raise BadRequest()
        fields[key.lower()] = value.strip(" ")
    if fields.get("host") != HOST:
        raise BadRequest()
    if fields.get("origin", "http://"+HOST) != "http://"+HOST:
        raise BadRequest()
    if fields.get("sec-fetch-site", "none") not in ("none","same-origin"):
        raise BadRequest()
    if any(k in fields for k in ("transfer-encoding","expect","range","upgrade",
                                "forwarded","x-forwarded-for","x-forwarded-host",
                                "x-forwarded-proto","proxy-connection")):
        raise BadRequest()
    if fields.get("content-length", "0") != "0":
        raise BadRequest()
    if method not in ("GET","HEAD"):
        raise MethodNotAllowed()
    return method, path


class Reader:
    def __init__(self, store, *, qualification=None):
        self.store = store
        self.qualification = qualification
        self.lease_observation = None
        self.last = None
        self.anchor = None
        self._structure_cache = local.PNGStructureCache()

    def now(self, *, grant=None):
        if self.qualification is not None:
            observation = self.qualification.observe()
            vp.require(observation.purpose == SERVING and
                       (grant is None or observation.grant == grant), "reader lease purpose or grant changed")
            now = observation.now
            vp.require(self.last is None or now >= self.last, "qualified clock rollback")
            self.last = now
            self.lease_observation = observation
            return now
        vp.require(self.store.volume_policy is None, "dedicated reader requires time qualification")
        now = self.store.clock()
        gallery.now_check(now)
        tick = time.monotonic()
        vp.require(self.last is None or now >= self.last, "reader clock rollback")
        if self.anchor is not None:
            wall, previous = self.anchor
            expected = wall + timedelta(seconds=tick-previous)
            vp.require(now >= expected-timedelta(seconds=2), "reader clock rollback")
            if now > expected:
                self.anchor = (now,tick)
        else:
            self.anchor = (now,tick)
        self.last = now
        return now

    def send_budget(self, now, expiry):
        limit = float("inf") if expiry is None else (expiry-now).total_seconds()
        if self.qualification is not None:
            observation = self.lease_observation
            vp.require(observation is not None and observation.now == now,
                       "missing send qualification")
            tick = boot_tick()
            vp.require(tick >= observation.sample_tick, "monotonic rollback during send")
            stop = observation.deadline_tick
            if expiry is not None:
                delta = expiry-now
                micros = (delta.days*86400+delta.seconds)*1_000_000 + delta.microseconds
                stop = min(stop, observation.sample_tick + micros*1000*100//101)
            limit = (stop-tick)/NS
        return limit

    def response(self, path):
        # Validate every series including expired/protected evidence; do not
        # serve even an unrelated file if the inventory is inconsistent.
        with self.store._locked(read_only=True) as (fd, dev, state):
            start = self.now()
            grant = None if self.qualification is None else self.lease_observation.grant
            # Use the lower UTC bound for admission of creation/ledger times;
            # use the upper bound exclusively for expiry decisions.
            inventory_now = start if self.qualification is None else self.lease_observation.lower
            ledger, series, _ = self.store._inventory(fd, dev, state, inventory_now, self._structure_cache)
            real = ledger["mode"] == historical.MODE
            vp.require(not real or self.qualification is not None, "historical reader requires qualification")
            now = self.now(grant=grant)
            valid = [s for s in series if now < s.expires]
            if path in ("/","/index.html"):
                valid.sort(key=lambda s:(local.capture(s.receipt)["created_at"],
                                         local.capture_id(s.receipt)),reverse=True)
                unavailable = ([{"artifact_id":s.receipt["original"]["artifact_id"], "reason":"EXPIRED"}
                                for s in series if now >= s.expires] if real else [])
                body = gallery.render_html(valid, unavailable, now, local_synthetic=not real,
                                           local_historical=real).encode()
                vp.require(len(body) <= MAX_INDEX, "reader HTML exceeds limit")
                expiry = min((s.expires for s in valid),default=None)
                result = Response(body,"text/html; charset=utf-8",expiry)
            else:
                match = ROUTE.fullmatch(path)
                if not match:
                    return None
                platform, cid, name = match.groups()
                if not local.ID.fullmatch(cid):
                    return None
                selected = next((s for s in valid if
                                 local.capture(s.receipt)["platform"]==platform and
                                 local.capture_id(s.receipt)==cid),None)
                if selected is None:
                    return None
                pins = {i["path"]:(i["sha256"],i["size"],vp.MAX_PNG,"image/png")
                        for i in selected.manifest["images"]}
                pins["manifest.json"]=(local.manifest_pin(selected.receipt),None,
                                       vp.MAX_MANIFEST,"application/json")
                sums = "".join(f"{h}  {n}\n" for n,(h,*_) in sorted(pins.items())).encode()
                pins["SHA256SUMS"]=(gallery.digest(sums),len(sums),gallery.MAX_SUMS,"text/plain; charset=utf-8")
                if name not in pins:
                    return None
                pin, expected_size, limit, content_type = pins[name]
                with self.store.directory(fd,"series",dev) as sf, self.store.directory(sf,platform,dev) as pf, self.store.directory(pf,cid,dev) as bundle:
                    size, digest, body = self.store.read(bundle,name,limit,collect=True)
                vp.require(hmac.compare_digest(digest,pin) and
                           (expected_size is None or expected_size==size),"response bytes differ")
                result = Response(body,content_type,selected.expires)
            if self.store.volume_policy is not None:
                self.store.volume_policy.verify(fd)
            final_now = self.now(grant=grant)
            if result.expiry is not None and final_now >= result.expiry:
                return None
            return replace(result, grant=grant)


def peer_allowed(conn, uid):
    try:
        if conn.family != socket.AF_UNIX or type(uid) is not int or uid <= 0:
            return False
        pid, actual, _ = struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i")))
        return pid > 0 and actual == uid
    except (OSError,struct.error):
        return False


def header_bytes(code, response):
    # The existing inline renderer script remains pinned; no network or framing.
    import base64
    import hashlib
    script = base64.b64encode(hashlib.sha256(gallery.SCRIPT.encode()).digest()).decode()
    csp = ("default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
           f"script-src 'sha256-{script}'; connect-src 'none'; object-src 'none'; "
           "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    return ("\r\n".join([
        f"HTTP/1.1 {code} {STATUSES[code]}",
        f"Content-Type: {response.content_type}",f"Content-Length: {len(response.body)}",
        "Connection: close","Cache-Control: no-store","Pragma: no-cache",
        "X-Content-Type-Options: nosniff","Referrer-Policy: no-referrer",
        "X-Frame-Options: DENY",f"Content-Security-Policy: {csp}",
        *(["Allow: GET, HEAD"] if code==405 else []),"",""
    ])).encode("ascii")


def error_response(code):
    return Response((STATUSES[code]+"\n").encode(),"text/plain; charset=utf-8")


def serve_connection(conn, reader, uid):
    if not peer_allowed(conn,uid):
        return
    deadline = time.monotonic()+REQUEST_SECONDS
    method = "GET"
    try:
        method,path = read_request(conn,min(deadline,time.monotonic()+HEADER_SECONDS))
        response = reader.response(path)
        code = 200 if response else 404
    except MethodNotAllowed:
        code,response = 405,None
    except BadRequest:
        code,response = 400,None
    except (OSError,ValueError,TypeError,KeyError,RecursionError,vp.PreviewError,RequestTimeout):
        code,response = 503,None
    if response is not None:
        try:
            vp.require(reader.qualification is None or response.grant is not None,
                       "missing response grant")
            now = reader.now(grant=response.grant)
            if response.expiry is not None and (response.expiry-now).total_seconds() <= 0:
                code,response = 404,None
        except (OSError,ValueError,TypeError,KeyError,vp.PreviewError):
            code,response = 503,None
    if response is None:
        response = error_response(code)
    stop = min(deadline,time.monotonic()+SEND_SECONDS)
    # Do not keep the storage lock during socket I/O. Bound the total
    # transmission by monotonic deadline and recheck wall TTL for every chunk.
    try:
        if code == 200:
            now = reader.now(grant=response.grant)
            stop = min(stop,time.monotonic()+reader.send_budget(now,response.expiry))
        def send(data):
            for offset in range(0,len(data),65536):
                remaining = stop-time.monotonic()
                now = reader.now(grant=response.grant) if code == 200 else None
                if code == 200:
                    remaining = min(remaining,reader.send_budget(now,response.expiry))
                if remaining <= 0:
                    raise RequestTimeout()
                conn.settimeout(remaining)
                conn.sendall(data[offset:offset+65536])
        send(header_bytes(code,response))
        if method != "HEAD":
            send(response.body)
    except (OSError,ValueError,TypeError,KeyError,RequestTimeout,vp.PreviewError):
        pass


def operator_uid(*, relay=False):
    # A root-approved UID/GID pin prevents accidental account recreation from
    # inheriting authorization. No default or caller-supplied UID in main().
    root_owned(CONFIG.parent.parent,directory=True)
    root_owned(CONFIG.parent,directory=True)
    s = root_owned(CONFIG,directory=False)
    vp.require(stat.S_IMODE(s.st_mode)==0o644,"invalid reader config mode")
    _,_,data = vp.read_regular(CONFIG,4096,collect=True)
    config = vp.load_manifest(data)
    vp.fields(config,{"schema","operator_uid","operator_gid"})
    account = pwd.getpwnam(OPERATOR)
    group = grp.getgrnam(OPERATOR)
    vp.require(type(config["schema"]) is int and config["schema"]==1
               and vp.positive(config["operator_uid"]) and vp.positive(config["operator_gid"])
               and config["operator_uid"]==account.pw_uid
               and account.pw_uid not in (pwd.getpwnam("debian").pw_uid,pwd.getpwnam("caddy").pw_uid)
               and config["operator_gid"]==account.pw_gid==group.gr_gid
               and account.pw_uid != 0
               and ((account.pw_uid == os.geteuid()) if relay else (account.pw_uid != os.geteuid())),
               "operator identity differs")
    parent = root_owned(SOCKET_PATH.parent,directory=True)
    st = SOCKET_PATH.lstat()
    vp.require(parent.st_gid==group.gr_gid and stat.S_IMODE(parent.st_mode)==0o751
               and stat.S_ISSOCK(st.st_mode) and st.st_uid==0 and st.st_gid==group.gr_gid
               and stat.S_IMODE(st.st_mode)==0o660,"socket permissions differ")
    return account.pw_uid


def inherited_socket():
    vp.require(os.environ.get("LISTEN_PID")==str(os.getpid())
               and os.environ.get("LISTEN_FDS")=="1","systemd socket activation required")
    sock = socket.socket(fileno=3)
    try:
        vp.require(sock.family==socket.AF_UNIX and sock.type==socket.SOCK_STREAM
                   and sock.getsockopt(socket.SOL_SOCKET,socket.SO_ACCEPTCONN)==1
                   and sock.getsockname()==str(SOCKET_PATH),"wrong inherited listener")
        return sock
    except BaseException:
        sock.close()
        raise


def alarm(_signum,_frame):
    raise RequestTimeout()


def main():
    import sys
    if len(sys.argv)!=1:
        return 2
    try:
        vp.require(os.geteuid()!=0,"reader must not run as root")
        uid = operator_uid()
        access = load_access()
        vp.require(os.geteuid() == access.reader_uid and uid not in (access.writer_uid, access.reader_uid), "reader identity differs")
        reader = Reader(Store(STORE,volume_policy=DedicatedVolume(),access=access),
                        qualification=LeaseClock(purposes=(SERVING,)))
        reader.now()
        signal.signal(signal.SIGALRM,alarm)
        with inherited_socket() as listener:
            # Every response/chunk rechecks the durable boot-bound lease.
            # A missing or expired lease never falls back to wall time.
            while True:
                conn,_ = listener.accept()
                with conn:
                    signal.setitimer(signal.ITIMER_REAL,REQUEST_SECONDS)
                    try:
                        serve_connection(conn,reader,uid)
                    except (OSError,RequestTimeout,vp.PreviewError):
                        pass
                    finally:
                        signal.setitimer(signal.ITIMER_REAL,0)
    except (OSError,ValueError,KeyError,TypeError,vp.PreviewError):
        print("Visual Preview reader refused startup",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
