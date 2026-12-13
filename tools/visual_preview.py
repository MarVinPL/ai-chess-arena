"""Read-only Visual Preview v1 contract (#566); not build/release authorization.

The caller supplies independently verified CI/release metadata and a trusted
capture context. A manifest and its hashes alone do not prove provenance,
runtime capture, signing, or redaction. No build, launch, upload or deletion.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import struct
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.android_release_fingerprint import DIGEST, PACKAGE, SHA, valid_hex
from tools.android_release_registry import CERTIFICATE, RegistryError, validate_release_metadata

REPOSITORY = "MarVinPL/ai-chess-arena"
SCHEMA = 1
RETENTION_DAYS = 7
MAX_MANIFEST = 64 * 1024
MAX_PNG = 8 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
MAX_IMAGES = 12
MAX_DIMENSION = 4096
MAX_DECODED = 32 * 1024 * 1024
MAX_APK = 200 * 1024 * 1024
TOKEN = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]{0,63}")
UTC_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
SOURCE_FIELDS = {"kind", "repository", "platform", "abi", "source_sha",
                 "build_sha", "workflow_sha", "input_sha256", "version",
                 "version_code", "run_id", "run_attempt", "job_id", "pr",
                 "artifact_id", "release_asset_id", "release_id", "release_operation_id",
                 "provenance_sha256", "package_id",
                 "package_sha256", "package_size", "certificate_sha256"}
CAPTURE_FIELDS = {"repository", "platform", "source_sha", "version", "run_id",
                  "run_attempt", "job_id", "pr", "runner", "runner_image", "runtime",
                  "runtime_version", "data_profile", "created_at"}
MANIFEST_FIELDS = {"schema", "status", "source", "capture", "artifact_name", "created_at",
                   "expires_at", "retention_days", "images"}
IMAGE_FIELDS = {"scenario", "theme", "width", "height", "path", "size", "sha256"}


class PreviewError(ValueError):
    """Invalid or inconsistent preview evidence."""


def require(condition, message):
    if not condition:
        raise PreviewError(message)


def fields(value, expected):
    require(type(value) is dict and value.keys() == expected, "invalid fields")


def positive(value, limit=2**63 - 1):
    return type(value) is int and 0 < value <= limit


def optional_id(value):
    return value is None or positive(value)


def matches(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def strict_time(value):
    require(matches(value, UTC_TIME), "timestamp must be UTC seconds")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise PreviewError("invalid timestamp") from exc


def validate_capture(value):
    fields(value, CAPTURE_FIELDS)
    require(value["repository"] == REPOSITORY, "wrong repository")
    require(value["platform"] in ("android", "www"), "platform not active")
    require(valid_hex(value["source_sha"], SHA) and matches(value["version"], VERSION),
            "invalid capture identity")
    require(all(positive(value[k]) for k in ("run_id", "run_attempt", "job_id"))
            and optional_id(value["pr"]), "invalid capture run")
    require(value["runner"] == "github-hosted-standard"
            and value["data_profile"] == "synthetic-offline"
            and matches(value["runner_image"], VERSION),
            "unsafe capture environment")
    require(value["runtime"] == ("android-emulator" if value["platform"] == "android"
                                 else "chromium")
            and matches(value["runtime_version"], VERSION)
            and all(value[k].lower() not in ("unknown", "latest", "stable", "none")
                    for k in ("runner_image", "runtime_version")), "invalid runtime")
    strict_time(value["created_at"])


def validate_source(value):
    fields(value, SOURCE_FIELDS)
    require(value["repository"] == REPOSITORY, "wrong source repository")
    require(all(valid_hex(value[k], SHA) for k in ("source_sha", "build_sha", "workflow_sha"))
            and valid_hex(value["input_sha256"], DIGEST)
            and value["source_sha"] == value["build_sha"]
            and matches(value["version"], VERSION), "invalid source identity")
    require(all(positive(value[k]) for k in ("run_id", "run_attempt", "job_id"))
            and optional_id(value["pr"]), "invalid source run")
    release_fields = ("artifact_id", "release_asset_id", "release_id",
                      "release_operation_id", "provenance_sha256")
    package_fields = release_fields + ("version_code", "package_id",
                                      "package_sha256", "package_size", "certificate_sha256")
    if value["kind"] == "web-checkout":
        require(value["platform"] == "www" and value["abi"] is None
                and all(value[k] is None for k in package_fields), "invalid WWW source")
        return
    require(value["kind"] in ("android-compile-only", "android-release")
            and value["platform"] == "android" and value["abi"] == "arm64-v8a"
            and value["package_id"] == PACKAGE
            and positive(value["version_code"], 999999999)
            and positive(value["package_size"], MAX_APK - 1)
            and valid_hex(value["package_sha256"], DIGEST)
            and valid_hex(value["certificate_sha256"], DIGEST), "invalid APK identity")
    if value["kind"] == "android-compile-only":
        require(all(value[k] is None for k in release_fields),
                "compile-only APK cannot be uploaded")
    else:
        require(all(positive(value[k]) for k in ("artifact_id", "release_asset_id", "release_id"))
                and all(valid_hex(value[k], DIGEST) for k in ("release_operation_id", "provenance_sha256"))
                and value["certificate_sha256"] == CERTIFICATE, "missing or invalid release identity")


def source_from_release(verified_metadata):
    """Map independently authenticated registry metadata; reuse its validator.

    The registry validator checks structure, not authenticity. The caller must
    obtain authenticated PUBLISHED metadata and independently verify the APK
    signature/ABI and release evidence before using this adapter.
    """
    try:
        validate_release_metadata(verified_metadata)
    except RegistryError as exc:
        raise PreviewError("invalid release registry evidence") from exc
    m = verified_metadata
    source = dict(kind="android-release", repository=m["repository"], platform="android",
                  abi=m["abi"], source_sha=m["source_sha"], build_sha=m["source_sha"],
                  workflow_sha=m["workflow_sha"], input_sha256=m["build_fingerprint"],
                  version=m["version_name"], version_code=m["version_code"],
                  run_id=m["run_id"], run_attempt=m["run_attempt"], job_id=m["job_id"],
                  pr=m["source_pr"], artifact_id=m["artifact_id"],
                  release_asset_id=m["asset_id"], release_id=m["release_id"],
                  release_operation_id=m["release_operation_id"],
                  provenance_sha256=m["provenance_sha256"], package_id=m["package_id"],
                  package_sha256=m["signed_apk_sha256"], package_size=m["asset_size"],
                  certificate_sha256=m["certificate_sha256"])
    validate_source(source)
    return source


def read_regular(path, limit, *, dir_fd=None, collect=False, check_fd=None):
    """Bounded, non-following read of a regular file; never follow a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    try:
        before = os.fstat(fd)
        if check_fd is not None:
            check_fd(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                and positive(before.st_size, limit), "unsafe file or size")
        digest = hashlib.sha256()
        data = bytearray() if collect else None
        size = 0
        while chunk := os.read(fd, min(1024 * 1024, limit + 1 - size)):
            size += len(chunk)
            require(size <= limit, "file exceeds limit")
            digest.update(chunk)
            if data is not None:
                data.extend(chunk)
        after = os.fstat(fd)
        if check_fd is not None:
            check_fd(fd)
        require(size == before.st_size == after.st_size
                and before.st_mtime_ns == after.st_mtime_ns
                and before.st_ctime_ns == after.st_ctime_ns, "file changed while reading")
        return size, digest.hexdigest(), bytes(data) if data is not None else None
    finally:
        os.close(fd)


def validate_source_context(capture, source):
    """Check trusted identity independently of file availability."""
    validate_capture(capture)
    validate_source(source)
    require(all(source[k] == capture[k] for k in ("repository", "platform", "source_sha",
                                                   "version")), "requested source differs")
    if source["kind"] != "android-release":
        require(all(source[k] == capture[k] for k in ("run_id", "run_attempt", "job_id", "pr")),
                "same-job source required")


def qualify_source(capture, source, *, apk_path=None):
    """Return READY or UNAVAILABLE; invalid evidence raises, never requests BUILD.

    Source metadata is an independently verified adapter output, never sourced
    from the preview manifest. For compile-only APK, only the same CI job may
    supply the already verified file. For WWW, the caller verifies the exact
    checkout and input digest before invoking this function.
    """
    validate_capture(capture)
    if source is None:
        require(apk_path is None, "APK without source evidence")
        return "UNAVAILABLE"
    validate_source_context(capture, source)
    if source["kind"] == "web-checkout":
        require(apk_path is None, "WWW cannot have APK")
        return "READY"
    if apk_path is None:
        return "UNAVAILABLE"
    try:
        size, digest, _ = read_regular(apk_path, MAX_APK - 1)
    except FileNotFoundError:
        return "UNAVAILABLE"
    except OSError as exc:
        raise PreviewError("unsafe APK") from exc
    require(size == source["package_size"] and hmac.compare_digest(digest, source["package_sha256"]),
            "APK bytes differ from verified source")
    return "READY"


def artifact_name(capture):
    """Stable preview artifact name; GitHub assigns its numeric ID after upload."""
    validate_capture(capture)
    return (f"visual-preview-{capture['platform']}-{capture['source_sha']}-"
            f"{capture['run_id']}-{capture['run_attempt']}-{capture['job_id']}")


def png_name(scenario, theme, width, height):
    require(matches(scenario, TOKEN) and theme in ("light", "dark", "system")
            and positive(width, MAX_DIMENSION) and positive(height, MAX_DIMENSION),
            "invalid screenshot identity")
    return f"{scenario}-{theme}-{width}x{height}.png"


# Bound transient decoded output and compressed input slices independently.
_PNG_INPUT_BLOCK = 64 * 1024
_PNG_OUTPUT_BLOCK = 512 * 1024


def png_dimensions(data):
    """Check normalized 8-bit RGB/RGBA PNG, including bounded image stream.

    Preserve the existing chunk/CRC/size/scanline contract without assembling
    a second compressed image or allocating the entire decoded image.
    """
    require(type(data) is bytes and 0 < len(data) <= MAX_PNG
            and data.startswith(b"\x89PNG\r\n\x1a\n"), "not bounded PNG")
    view = memoryview(data)
    pos, dimensions, stride, expected = 8, None, 0, 0
    compressed_size = decoded = 0
    decoder = zlib.decompressobj()

    def feed(block):
        nonlocal decoded
        while True:
            # One extra byte detects expansion beyond the exact expected size.
            limit = min(_PNG_OUTPUT_BLOCK, expected - decoded + 1)
            raw = decoder.decompress(block, limit)
            require(decoded + len(raw) <= expected, "invalid PNG scanlines")
            first = (-decoded) % stride
            require(max(raw[first::stride], default=0) <= 4, "invalid PNG scanlines")
            decoded += len(raw)
            require(not decoder.unused_data, "invalid PNG scanlines")
            tail = decoder.unconsumed_tail
            if tail:
                block = tail
            elif len(raw) == limit and not decoder.eof:
                # A max_length-limited call may have buffered output.
                block = b""
            else:
                break

    while pos + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + length
        require(end <= len(data), "invalid PNG chunk")
        payload = view[pos + 8:end - 4]
        crc, = struct.unpack_from(">I", data, end - 4)
        require(zlib.crc32(payload, zlib.crc32(kind)) & 0xFFFFFFFF == crc, "PNG CRC differs")
        if dimensions is None:
            require(kind == b"IHDR" and length == 13, "missing PNG IHDR")
            width, height, depth, color, compression, filtering, interlace = struct.unpack(
                ">IIBBBBB", payload)
            require(positive(width, MAX_DIMENSION) and positive(height, MAX_DIMENSION)
                    and depth == 8 and color in (2, 6)
                    and compression == filtering == interlace == 0, "invalid PNG header")
            dimensions = (width, height)
            stride = width * (3 if color == 2 else 4) + 1
            expected = height * stride
            require(expected <= MAX_DECODED, "decoded PNG exceeds limit")
        elif kind == b"IDAT":
            compressed_size += length
            try:
                for offset in range(0, length, _PNG_INPUT_BLOCK):
                    feed(payload[offset:offset + _PNG_INPUT_BLOCK])
            except zlib.error as exc:
                raise PreviewError("invalid PNG compression") from exc
        elif kind == b"IEND":
            require(length == 0 and compressed_size > 0 and end == len(data), "invalid PNG end")
            require(decoded == expected and decoder.eof and not decoder.unused_data
                    and not decoder.unconsumed_tail, "invalid PNG scanlines")
            return dimensions
        else:
            raise PreviewError("unexpected PNG chunk")
        pos = end
    raise PreviewError("truncated PNG")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_):
    raise PreviewError("nonfinite JSON value")


def load_manifest(data):
    require(type(data) is bytes and 0 < len(data) <= MAX_MANIFEST, "invalid manifest size")
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs,
                           parse_constant=_reject_constant)
        require(type(value) is dict, "manifest must be a JSON object")
        return value
    except PreviewError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise PreviewError("invalid manifest JSON") from exc


def validate_manifest(root, *, capture, source, now, apk_path=None):
    """Capture-stage validation; recheck source bytes before accepting PNGs."""
    require(qualify_source(capture, source, apk_path=apk_path) == "READY",
            "source unavailable")
    return _validate_bundle(root, capture=capture, source=source, now=now)


def validate_downloaded_preview(root, *, capture, source, now, expected_manifest_sha256):
    """Gallery-stage validation of already captured evidence; never authorize a source.

    A trusted receipt must bind the successful capture and manifest digest
    independently of the downloaded archive. No APK is required or uploaded.
    """
    validate_source_context(capture, source)
    require(valid_hex(expected_manifest_sha256, DIGEST), "trusted manifest digest required")
    return _validate_bundle(root, capture=capture, source=source, now=now,
                            expected_manifest_sha256=expected_manifest_sha256)


def validate_manifest_header(value, capture, source, now):
    """Validate immutable v1 metadata; not authorization to admit or serve."""
    fields(value, MANIFEST_FIELDS)
    require(type(value["schema"]) is int and value["schema"] == SCHEMA
            and value["status"] == "captured", "unsupported manifest")
    validate_source(value["source"])
    validate_capture(value["capture"])
    require(value["source"] == source and value["capture"] == capture,
            "manifest provenance differs")
    require(value["artifact_name"] == artifact_name(capture)
            and value["created_at"] == capture["created_at"],
            "artifact or creation identity differs")
    created, expires = strict_time(value["created_at"]), strict_time(value["expires_at"])
    require(type(value["retention_days"]) is int and 1 <= value["retention_days"] <= RETENTION_DAYS
            and expires - created == timedelta(days=value["retention_days"])
            and created <= now, "invalid retention")
    return expires


def _validate_bundle(root, *, capture, source, now, expected_manifest_sha256=None):
    """Validate a private, already materialized staging directory, not an archive.

    Callers must safely extract archives and prevent concurrent writers.
    Only manifest.json and the explicitly named PNGs may be present.
    Returns validated metadata and deterministic SHA256SUMS text; no writes.
    """
    require(isinstance(now, datetime) and now.utcoffset() is not None, "now must be timezone aware")
    root = Path(root)
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _, manifest_sha, raw = read_regular("manifest.json", MAX_MANIFEST, dir_fd=fd, collect=True)
            if expected_manifest_sha256 is not None:
                require(hmac.compare_digest(manifest_sha, expected_manifest_sha256),
                        "manifest digest differs from trusted receipt")
            value = load_manifest(raw)
            expires = validate_manifest_header(value, capture, source, now)
            require(now < expires, "invalid or expired retention")
            images = value["images"]
            require(type(images) is list and 1 <= len(images) <= MAX_IMAGES, "invalid image count")
            names, sums, total = set(), {"manifest.json": manifest_sha}, 0
            for image in images:
                fields(image, IMAGE_FIELDS)
                name = png_name(image["scenario"], image["theme"], image["width"], image["height"])
                require(image["path"] == name and name not in names
                        and positive(image["size"], MAX_PNG)
                        and valid_hex(image["sha256"], DIGEST), "invalid image record")
                names.add(name)
                total += image["size"]
                require(total <= MAX_TOTAL, "preview total exceeds limit")
                size, digest, data = read_regular(name, MAX_PNG, dir_fd=fd, collect=True)
                require(size == image["size"] and hmac.compare_digest(digest, image["sha256"]),
                        "PNG bytes differ")
                require(png_dimensions(data) == (image["width"], image["height"]),
                        "PNG dimensions differ")
                sums[name] = digest
            require(set(os.listdir(fd)) == names | {"manifest.json"}, "unexpected bundle entries")
        finally:
            os.close(fd)
    except OSError as exc:
        raise PreviewError("missing or unsafe bundle file") from exc
    return value, "".join(f"{digest}  {name}\n" for name, digest in sorted(sums.items()))
