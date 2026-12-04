"""Local-only HTTP adapter for one fixed SSH command per request.

No SSH forwarding, no proxy targets, no remote command interpolation,
no persistent cache. The local OS/user and verified SSH host are trusted.
"""
import argparse
import os
from pathlib import Path
import re
import socket
import subprocess
import time

from tools import visual_preview as vp
from tools import visual_preview_reader as reader
from tools import visual_preview_relay as relay
from tools.visual_preview_local_store import MAX_INDEX
from tools import visual_preview_gallery as gallery

LOCAL = ("127.0.0.1", 18790)
SSH = "/usr/bin/ssh"
DEADLINE = 45


def safe_path(value):
    p = Path(value)
    if (not p.is_absolute() or not re.fullmatch(r"/[A-Za-z0-9_./-]+", value)
            or not p.is_file()):
        raise ValueError("use an existing absolute key/known-hosts path without spaces")
    return str(p)


def ssh_args(host, port, identity, known_hosts, ssh_binary=SSH):
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host)
            or type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("invalid SSH host/port")
    identity, known_hosts = safe_path(identity), safe_path(known_hosts)
    ssh_binary = safe_path(ssh_binary)
    if not os.access(ssh_binary,os.X_OK):
        raise ValueError('SSH executable is not executable')
    options = [
        "BatchMode=yes", "IdentitiesOnly=yes", "IdentityAgent=none",
        "StrictHostKeyChecking=yes", "GlobalKnownHostsFile=/dev/null",
        "UserKnownHostsFile="+known_hosts, "UpdateHostKeys=no",
        "ClearAllForwardings=yes", "ControlMaster=no", "ControlPath=none",
        "ProxyCommand=none", "ProxyJump=none", "PermitLocalCommand=no",
        "RequestTTY=no", "CanonicalizeHostname=no", "ConnectTimeout=5",
        "ConnectionAttempts=1", "PasswordAuthentication=no",
        "KbdInteractiveAuthentication=no", "PreferredAuthentications=publickey",
        "ForwardAgent=no", "ForwardX11=no", "LogLevel=ERROR",
    ]
    return [ssh_binary, "-F", "/dev/null", "-T", "-i", identity, "-p", str(port),
            *[item for opt in options for item in ("-o", opt)],
            "--", reader.OPERATOR+"@"+host, relay.TOKEN]


def response_head(raw, method):
    """Only accept the exact reader security headers and bounded body."""
    if len(raw) > reader.MAX_HEADERS:
        raise ValueError("response headers exceed limit")
    lines = raw.decode("ascii").split("\r\n")
    m = re.fullmatch(r"HTTP/1\.1 ([0-9]{3}) (.+)", lines[0])
    if not m:
        raise ValueError("response status differs")
    code = int(m[1])
    if reader.STATUSES.get(code) != m[2]:
        raise ValueError("response status differs")
    types = {
        "text/html; charset=utf-8": MAX_INDEX, "image/png": vp.MAX_PNG,
        "application/json": vp.MAX_MANIFEST, "text/plain; charset=utf-8": gallery.MAX_SUMS,
    }
    if len(lines) < 3 or not lines[1].startswith("Content-Type: ") or not re.fullmatch(r"Content-Length: (0|[1-9][0-9]{0,8})", lines[2]):
        raise ValueError("response framing differs")
    typ = lines[1][14:]
    size = int(lines[2][16:])
    if typ not in types or size > types[typ] or (code != 200 and typ != "text/plain; charset=utf-8"):
        raise ValueError("response size/type differs")
    # Reuse the reader's exact header generation, including CSP hash.
    expected = reader.header_bytes(code, reader.Response(b"", typ)).replace(
        b"\r\nContent-Length: 0\r\n", f"\r\nContent-Length: {size}\r\n".encode(), 1)
    if raw+b"\r\n\r\n" != expected:
        raise ValueError("response headers differ")
    return 0 if method == "HEAD" else size


def deliver(conn, proc, method, deadline):
    fd = proc.stdout.fileno()
    raw = bytearray()
    while b"\r\n\r\n" not in raw:
        if len(raw) >= reader.MAX_HEADERS:
            raise ValueError("response headers exceed limit")
        data = relay.read_fd(fd, min(4096, reader.MAX_HEADERS-len(raw)), deadline)
        if not data:
            raise OSError("no response")
        raw.extend(data)
    header, _, tail = bytes(raw).partition(b"\r\n\r\n")
    size = response_head(header, method)
    if len(tail) > size:
        raise ValueError("response exceeds length")
    # Stream from the authenticated reader, no stored copies or replay.
    conn.settimeout(relay.remaining(deadline))
    conn.sendall(header+b"\r\n\r\n"+tail)
    left = size-len(tail)
    while left:
        data = relay.read_fd(fd, min(relay.CHUNK,left),deadline)
        if not data:
            raise OSError("incomplete response")
        conn.settimeout(relay.remaining(deadline))
        conn.sendall(data)
        left -= len(data)
    if relay.read_fd(fd, 1, deadline):
        raise ValueError("unexpected response tail")
    if proc.wait(timeout=relay.remaining(deadline)) != 0:
        raise OSError("SSH relay refused")


def handle(conn, argv):
    proc = None
    try:
        # Validate all browser headers before canonicalizing the request.
        method,path = reader.read_request(conn,time.monotonic()+reader.HEADER_SECONDS)
        method,request = relay.request_bytes(
            f"{method} {path} HTTP/1.1\r\nHost: {reader.HOST}\r\n\r\n".encode())
        deadline = time.monotonic()+DEADLINE
        proc = subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, shell=False)
        os.set_blocking(proc.stdin.fileno(), False)
        relay.write_fd(proc.stdin.fileno(),request,deadline)
        proc.stdin.close()  # explicit EOF, one request per SSH session
        deliver(conn,proc,method,deadline)
    except (OSError,ValueError,reader.BadRequest,subprocess.SubprocessError):
        # Close rather than appending a second HTTP response to a partial one.
        return False
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
    return True


def main():
    parser = argparse.ArgumentParser(description="Private Visual Preview loopback client")
    parser.add_argument("--host",required=True)
    parser.add_argument("--port",type=int,default=22)
    parser.add_argument("--identity",required=True)
    parser.add_argument("--known-hosts",required=True)
    parser.add_argument("--ssh-binary",default=SSH,help="absolute local OpenSSH executable (e.g. Termux)")
    args = parser.parse_args()
    try:
        argv = ssh_args(args.host,args.port,args.identity,args.known_hosts,args.ssh_binary)
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as listener:
            listener.bind(LOCAL)
            listener.listen(4)
            print("Visual Preview: http://"+reader.HOST,flush=True)
            while True:
                conn,_ = listener.accept()
                with conn:
                    handle(conn,argv)
    except (OSError,ValueError):
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
