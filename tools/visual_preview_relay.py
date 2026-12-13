"""One fixed-destination request per restricted SSH session, no shell or bind."""
from contextlib import contextmanager
import fcntl
import os
import pwd
import select
import socket
import struct
import stat
import sys
import time

from tools import visual_preview as vp
from tools import visual_preview_reader as reader
from tools import visual_preview_local as local

TOKEN = "arena-preview-relay-v1"
SESSION_SECONDS = 40
CHUNK = 65536
MAX_WIRE = vp.MAX_PNG + reader.MAX_HEADERS
LOCK_PATH = reader.SOCKET_PATH.parent / 'relay.lock'


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError()
    return seconds


def read_fd(fd, limit, deadline):
    if not select.select([fd], [], [], remaining(deadline))[0]:
        raise TimeoutError()
    return os.read(fd, limit)


def write_fd(fd, data, deadline):
    view = memoryview(data)
    while view:
        if not select.select([], [fd], [], remaining(deadline))[1]:
            raise TimeoutError()
        try:
            n = os.write(fd, view[:4096])
        except BlockingIOError:
            continue
        if n <= 0:
            raise OSError("closed output")
        view = view[n:]


def request_bytes(raw):
    header, sep, tail = raw.partition(b"\r\n\r\n")
    if not sep or tail or len(raw) > reader.MAX_HEADERS:
        raise reader.BadRequest()
    method, path = reader.parse_request(header)
    match = reader.ROUTE.fullmatch(path)
    if path not in ("/", "/index.html") and not (
        match and local.ID.fullmatch(match[2]) and (
            match[3] in ("manifest.json", "SHA256SUMS") or match[3].endswith(".png"))):
        raise reader.BadRequest()
    return method, (f"{method} {path} HTTP/1.1\r\nHost: {reader.HOST}\r\nConnection: close\r\n\r\n").encode("ascii")


def read_request_fd(fd, deadline):
    raw = bytearray()
    while len(raw) <= reader.MAX_HEADERS:
        data = read_fd(fd, min(4096, reader.MAX_HEADERS + 1 - len(raw)), deadline)
        if not data:
            return request_bytes(bytes(raw))
        raw.extend(data)
    raise reader.BadRequest()


def operator_actor():
    # Reuse the reader's root-approved pin and socket ownership contract.
    # operator_uid checks that its caller is not the operator; relay has a
    # separate explicit role, rather than weakening the reader's startup.
    uid = reader.operator_uid(relay=True)
    account = pwd.getpwnam(reader.OPERATOR)
    vp.require(os.getuid() == os.geteuid() == uid
               and os.getgid() == os.getegid() == account.pw_gid
               and set(os.getgroups()) <= {account.pw_gid}
               and set(os.getgrouplist(reader.OPERATOR, account.pw_gid)) == {account.pw_gid},
               "relay operator identity differs")
    for name in ("arena-visual-preview", "arena-visual-preview-reader"):
        role = pwd.getpwnam(name)
        vp.require(uid != role.pw_uid and account.pw_gid != role.pw_gid,
                   "relay overlaps storage identity")
    return uid



@contextmanager
def session_lock(gid):
    parent = reader.root_owned(LOCK_PATH.parent, directory=True)
    vp.require(parent.st_gid == gid and stat.S_IMODE(parent.st_mode) == 0o751,
               "relay lock parent differs")
    before = reader.root_owned(LOCK_PATH, directory=False)
    fd = os.open(LOCK_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        actual = os.fstat(fd)
        vp.require((before.st_dev, before.st_ino) == (actual.st_dev, actual.st_ino)
                   and stat.S_ISREG(actual.st_mode) and actual.st_nlink == 1
                   and actual.st_uid == 0 and actual.st_gid == gid
                   and stat.S_IMODE(actual.st_mode) == 0o640 and actual.st_size == 0,
                   "relay lock differs")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = LOCK_PATH.lstat()
        vp.require((current.st_dev,current.st_ino) == (actual.st_dev,actual.st_ino),
                   "relay lock replaced")
        yield
    finally:
        os.close(fd)

def connect_gallery(deadline):
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        conn.settimeout(min(2, remaining(deadline)))
        conn.connect(str(reader.SOCKET_PATH))
        # The listening socket is created by systemd PID 1, not the
        # service UID. Confirm actual peer credentials, fail closed.
        pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        vp.require((pid, uid, gid) == (1, 0, 0), "gallery listener identity differs")
        return conn
    except BaseException:
        conn.close()
        raise


def relay(in_fd, out_fd):
    deadline = time.monotonic() + SESSION_SECONDS
    _, request = read_request_fd(in_fd, min(deadline, time.monotonic()+reader.HEADER_SECONDS))
    # No socket connection before complete, validated request + EOF.
    with connect_gallery(deadline) as conn:
        conn.settimeout(remaining(deadline))
        conn.sendall(request)
        conn.shutdown(socket.SHUT_WR)
        count = 0
        while True:
            conn.settimeout(remaining(deadline))
            data = conn.recv(CHUNK)
            if not data:
                if not count:
                    raise OSError("empty gallery response")
                return
            count += len(data)
            vp.require(count <= MAX_WIRE, "gallery response exceeds limit")
            write_fd(out_fd, data, deadline)


def main():
    try:
        operator_actor()
        os.set_blocking(1, False)
        with session_lock(os.getegid()):
            relay(0, 1)
        return 0
    except (OSError, ValueError, KeyError, TypeError, struct.error, vp.PreviewError, reader.BadRequest):
        # No internal paths, user content or credential details on stdout.
        return 1


if __name__ == "__main__":
    # Only the restricted login executable can dispatch main().
    raise SystemExit(2)
