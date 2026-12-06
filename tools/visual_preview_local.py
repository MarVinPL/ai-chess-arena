"""Local Visual Preview v2 evidence contract (6P.1).

Synthetic v2 and the explicitly pinned historical v1 import have separate
receipt types. No real Agent Browser producer is qualified here.
The trusted writer supplies an independently approved receipt, not a receipt
derived from the submitted manifest.
"""
from __future__ import annotations

import hmac
from collections import OrderedDict
import os
import re
from datetime import timedelta

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery

ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
CAPTURE_FIELDS = {
    "origin", "evidence_class", "repository", "platform", "capture_id",
    "execution_id", "source_sha", "build_sha", "input_sha256", "version",
    "runtime", "runtime_version", "runtime_release_sha256", "data_profile",
    "created_at", "expires_at",
}
RECEIPT_FIELDS = {"schema", "capture", "manifest_sha256", "protected"}
MANIFEST_FIELDS = {"schema", "status", "capture", "images"}


def is_historical(receipt):
    return type(receipt) is dict and type(receipt.get("schema")) is int and receipt["schema"] == 3


def capture(receipt):
    return receipt["original"]["capture"] if is_historical(receipt) else receipt["capture"]


def capture_id(receipt):
    return receipt["capture_id"] if is_historical(receipt) else capture(receipt)["capture_id"]


def manifest_pin(receipt):
    return receipt["original"]["manifest_sha256"] if is_historical(receipt) else receipt["manifest_sha256"]


def execution_key(receipt):
    if is_historical(receipt):
        return ("github", *gallery.series_key(receipt["original"]))
    return ("vps", capture(receipt)["execution_id"])


def validate_receipt(receipt, now):
    gallery.now_check(now)
    if is_historical(receipt):
        from tools import visual_preview_historical as historical
        return historical.validate_receipt(receipt, now)
    vp.fields(receipt, RECEIPT_FIELDS)
    vp.require(type(receipt["schema"]) is int and receipt["schema"] == 2
               and type(receipt["protected"]) is bool
               and vp.valid_hex(receipt["manifest_sha256"], vp.DIGEST),
               "invalid local receipt")
    c = receipt["capture"]
    vp.fields(c, CAPTURE_FIELDS)
    vp.require(c["origin"] == "vps" and c["evidence_class"] == "synthetic-test"
               and c["runtime"] == "synthetic-fixture"
               and c["data_profile"] == "synthetic-offline",
               "real producer not qualified; synthetic test only")
    vp.require(c["repository"] == vp.REPOSITORY and c["platform"] in gallery.PLATFORMS
               and vp.matches(c["capture_id"], ID) and vp.matches(c["execution_id"], ID)
               and c["capture_id"] != c["execution_id"]
               and vp.valid_hex(c["source_sha"], vp.SHA)
               and c["source_sha"] == c["build_sha"]
               and vp.valid_hex(c["input_sha256"], vp.DIGEST)
               and vp.valid_hex(c["runtime_release_sha256"], vp.DIGEST)
               and vp.matches(c["version"], vp.VERSION)
               and vp.matches(c["runtime_version"], vp.VERSION)
               and c["runtime_version"].lower() not in ("unknown", "latest", "stable", "none"),
               "invalid local capture identity")
    created, expiry = (vp.strict_time(c[k]) for k in ("created_at", "expires_at"))
    vp.require(created <= now and created < expiry <= created + timedelta(days=vp.RETENTION_DAYS),
               "invalid local capture times")
    return expiry


class PNGStructureCache:
    """Bounded, process-local positive structural proofs, never authorization.

    All keys originate from the exact current bytes hashed by read_regular.
    No persisted state, timestamps, file identities or negative results.
    Each new reader/version starts cold; admission/recovery do not use it.
    """
    LIMIT = vp.MAX_IMAGES * gallery.LIMIT * len(gallery.PLATFORMS)

    def __init__(self):
        self._proofs = OrderedDict()

    def check(self, data, digest, width, height):
        key = (digest, len(data), width, height)
        if key in self._proofs:
            self._proofs.move_to_end(key)
            return
        vp.require(vp.png_dimensions(data) == (width, height), "local PNG differs")
        self._proofs[key] = None
        if len(self._proofs) > self.LIMIT:
            self._proofs.popitem(last=False)


def validate_bundle(fd, receipt, now, *, stored=False, allow_expired=False, structure_cache=None, access=None):
    """Bounded flat directory read, no mutation or browser invocation."""
    def read(name, limit):
        kwargs = {"dir_fd": fd, "collect": True}
        if access is not None:
            vp.require(stored, "access policy only for stored bundles")
            kwargs["check_fd"] = lambda f: access.check(f, os.fstat(fd).st_dev, directory=False)
        return vp.read_regular(name, limit, **kwargs)
    expiry = validate_receipt(receipt, now)
    vp.require(allow_expired or now < expiry, "local series expired")
    _, pin, data = read("manifest.json", vp.MAX_MANIFEST)
    vp.require(hmac.compare_digest(pin, manifest_pin(receipt)), "local manifest pin differs")
    m = vp.load_manifest(data)
    if is_historical(receipt):
        vp.require(stored or not allow_expired, "expired validation is stored-only")
        original = receipt["original"]
        manifest_expiry = vp.validate_manifest_header(m, original["capture"], original["source"], now)
        vp.require(m["retention_days"] == original["retention_days"], "historical retention differs")
        expiry = min(expiry, manifest_expiry)
        vp.require(allow_expired or now < expiry, "historical series expired")
    else:
        vp.fields(m, MANIFEST_FIELDS)
        vp.require(type(m["schema"]) is int and m["schema"] == 2
                   and m["status"] == "synthetic-test" and m["capture"] == receipt["capture"],
                   "local manifest identity differs")
    images = m["images"]
    vp.require(type(images) is list and 1 <= len(images) <= vp.MAX_IMAGES, "invalid local image count")
    names = set()
    sums = {"manifest.json": pin}
    total = 0
    for i in images:
        vp.fields(i, vp.IMAGE_FIELDS)
        name = vp.png_name(i["scenario"], i["theme"], i["width"], i["height"])
        vp.require(i["path"] == name and name not in names
                   and vp.positive(i["size"], vp.MAX_PNG) and vp.valid_hex(i["sha256"], vp.DIGEST),
                   "invalid local image")
        names.add(name)
        total += i["size"]
        vp.require(total <= vp.MAX_TOTAL, "local series too large")
        size, digest, raw = read(name, vp.MAX_PNG)
        vp.require(size == i["size"] and hmac.compare_digest(digest, i["sha256"]), "local PNG differs")
        if structure_cache is None:
            vp.require(vp.png_dimensions(raw) == (i["width"], i["height"]), "local PNG differs")
        else:
            vp.require(stored and type(structure_cache) is PNGStructureCache, "invalid structure proof cache")
            structure_cache.check(raw, digest, i["width"], i["height"])
        sums[name] = digest
    if capture(receipt)["platform"] == "www":
        from tools.www_visual_preview import expected_images
        expected = {(s, w, h, n) for s, w, h, n in expected_images()}
        vp.require({(i["scenario"], i["width"], i["height"], i["path"]) for i in images}
                   == expected, "incomplete local WWW series")
    _, _, checksums = read("SHA256SUMS", gallery.MAX_SUMS)
    vp.require(checksums == "".join(f"{h}  {n}\n" for n,h in sorted(sums.items())).encode(),
               "local SHA256SUMS differs")
    entries = names | {"manifest.json", "SHA256SUMS"}
    if stored:
        _, _, data = read("receipt.json", vp.MAX_MANIFEST)
        stored_receipt = vp.load_manifest(data)
        if is_historical(receipt):
            from tools import visual_preview_historical as historical
            historical.validate_receipt(stored_receipt, now)
            vp.require(historical.canonical(stored_receipt) == historical.canonical(receipt),
                       "stored historical receipt differs")
        else:
            vp.require(stored_receipt == receipt, "stored receipt differs from trusted ledger")
        entries.add("receipt.json")
    actual = set()
    with os.scandir(fd) as scan:
        for entry in scan:
            vp.require(entry.name in entries and len(actual) < len(entries),
                       "unknown local bundle entry")
            actual.add(entry.name)
    vp.require(actual == entries, "missing local bundle entry")
    return m, expiry
