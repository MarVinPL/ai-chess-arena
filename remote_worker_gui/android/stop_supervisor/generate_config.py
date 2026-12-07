"""Generate only public, explicit companion trust configuration."""
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


def generate(path):
    origin = os.environ["ARENA_SUPERVISOR_ORIGIN"]
    worker = os.environ["ARENA_SUPERVISOR_WORKER_ID"]
    cert = os.environ["ARENA_SUPERVISOR_WORKER_CERT_SHA256"]
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or not parsed.hostname
            or not re.fullmatch(r"[a-z0-9.-]+", parsed.hostname)
            or parsed.netloc != parsed.hostname or parsed.path
            or parsed.query or parsed.fragment or origin != "https://" + parsed.hostname
            or len(origin) > 261):
        raise ValueError("Require canonical HTTPS origin without port/path")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,96}", worker):
        raise ValueError("Invalid Worker identity")
    if not re.fullmatch(r"[a-f0-9]{64}", cert):
        raise ValueError("Require exact Worker signing certificate SHA-256")
    with Path(path).open("x", encoding="utf-8") as out:
        out.write("package pl.arena.stopprobe;\nfinal class SupervisorConfig {\n")
        for field, value in (("ORIGIN", origin), ("WORKER_ID", worker), ("WORKER_CERT", cert)):
            out.write("    static final String " + field + " = " + json.dumps(value) + ";\n")
        out.write("}\n")


if __name__ == "__main__":
    generate(sys.argv[1])
