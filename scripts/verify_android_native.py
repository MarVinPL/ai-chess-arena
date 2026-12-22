"""Verify packaged ARM64 ELF shared libraries and 16 KiB load segments.

Reads bytes as data, never extracts or executes libraries. API31 system
library names are from the qualified NDK r30 meta/system_libs.json.
Exactly one packaged entry may be a PIE executable rather than a shared
library: the optional nord engine (#861), which must name the Android
64-bit dynamic linker as its interpreter.
"""
import argparse
import re
import struct
import stat
import zipfile
from pathlib import Path

SYSTEM = frozenset("""libEGL.so libGLESv1_CM.so libGLESv2.so libGLESv3.so
libOpenMAXAL.so libOpenSLES.so libaaudio.so libamidi.so libandroid.so
libbinder_ndk.so libc.so libcamera2ndk.so libdl.so libicu.so libjnigraphics.so
liblog.so libm.so libmediandk.so libnativehelper.so libnativewindow.so
libneuralnetworks.so libstdc++.so libsync.so libvulkan.so libz.so""".split())
WORKER = frozenset("lib" + n + ".so" for n in
                   ("llama", "ggml", "ggml-base",
                    # One CPU backend per instruction set; the bridge picks one at runtime.
                    "ggml-cpu-android_armv8.0_1", "ggml-cpu-android_armv8.2_1",
                    "ggml-cpu-android_armv8.2_2", "ggml-cpu-android_armv8.6_1",
                    "arena_llama_bridge", "arena_worker_lib"))
# PIE executables packaged as jniLibs so Android extracts them to
# nativeLibraryDir (the only app location they may run from).
EXECUTABLES = frozenset({"libnord_engine.so"})
INTERPRETER = b"/system/bin/linker64\0"
LIB = re.compile(r"lib[A-Za-z0-9_.+-]+[.]so")
PAGE = 16384
LIMIT = 536870912


def require(ok, message):
    if not ok:
        raise ValueError(message)


def elf(data, executable=False):
    require(len(data) >= 64 and data[:7] == b"\x7fELF\x02\x01\x01",
            "not little-endian ELF64")
    h = struct.unpack_from("<16sHHIQQQIHHHHHH", data)
    require(h[1:4] == (3, 183, 1) and h[8:10] == (64, 56) and
            0 < h[10] <= 1024 and 64 <= h[5] <= len(data) - h[10] * 56,
            "not bounded AArch64 ET_DYN")
    loads, dynamic, interpreters = [], [], 0
    for i in range(h[10]):
        kind, _, offset, vaddr, _, filesz, memsz, align = struct.unpack_from(
            "<IIQQQQQQ", data, h[5] + i * 56)
        require(offset <= len(data) and filesz <= len(data) - offset,
                "ELF segment exceeds file")
        if kind == 3:
            require(executable and data[offset:offset + filesz] == INTERPRETER,
                    "unexpected ELF interpreter")
            interpreters += 1
            require(interpreters == 1, "duplicate ELF interpreter")
        if kind == 1:
            require(filesz <= memsz and align >= PAGE and align & (align - 1) == 0 and
                    offset % align == vaddr % align, "unaligned PT_LOAD")
            loads.append((offset, vaddr, filesz))
        elif kind == 2:
            dynamic.append((offset, vaddr, filesz))
    require(loads and len(dynamic) == 1, "missing or ambiguous ELF load/dynamic segments")
    require(interpreters == (1 if executable else 0), "missing ELF interpreter")
    offset, vaddr, size = dynamic[0]
    require(size > 0 and size % 16 == 0 and size <= 1048576 and
            any(v <= vaddr and vaddr + size <= v + n and offset == o + vaddr - v
                for o, v, n in loads), "invalid dynamic table")
    strings, needed, strsize, terminated = None, [], None, False
    for pos in range(offset, offset + size, 16):
        tag, value = struct.unpack_from("<qQ", data, pos)
        if tag == 0:
            terminated = True
            break
        if tag == 1:
            require(len(needed) < 256, "too many DT_NEEDED entries")
            needed.append(value)
        elif tag == 5:
            require(strings is None, "duplicate DT_STRTAB")
            strings = value
        elif tag == 10:
            require(strsize is None, "duplicate DT_STRSZ")
            strsize = value
    require(terminated and strings is not None and strsize is not None and 0 < strsize <= 4_194_304,
            "incomplete dynamic table")
    matches = [o + strings - v for o, v, n in loads
               if v <= strings and strings + strsize <= v + n]
    require(len(matches) == 1, "invalid ELF string table")
    table = data[matches[0]:matches[0] + strsize]
    result = set()
    for pos in needed:
        require(pos < len(table), "invalid DT_NEEDED offset")
        end = table.find(b"\0", pos, pos + 257)
        require(end >= 0, "unterminated DT_NEEDED")
        name = table[pos:end].decode("ascii")
        require(LIB.fullmatch(name) is not None and name not in result, "invalid DT_NEEDED")
        result.add(name)
    return result


def verify_apk(path, kind="worker"):
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= LIMIT,
            "unsafe APK")
    result = {}
    total = 0
    with zipfile.ZipFile(path) as archive:
        seen = set()
        require(len(archive.infolist()) <= 20_000, "too many APK entries")
        for entry in archive.infolist():
            name = entry.filename
            require(name not in seen, "duplicate APK entry")
            seen.add(name)
            if not name.endswith(".so"):
                continue
            parts = name.split("/")
            require(len(parts) == 3 and parts[:2] == ["lib", "arm64-v8a"] and
                    LIB.fullmatch(parts[2]) is not None, "unexpected packaged native path")
            require(stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG),
                    "non-regular native APK entry")
            require(0 < entry.file_size <= LIMIT and total + entry.file_size <= LIMIT,
                    "oversized native input")
            total += entry.file_size
            result[parts[2]] = elf(archive.read(entry), parts[2] in EXECUTABLES)
    mandatory = WORKER if kind == "worker" else {"libarena_stop_probe.so"}
    require(mandatory <= result.keys(), "required native libraries absent")
    for name, deps in result.items():
        require(deps <= (result.keys() | SYSTEM), "unresolved DT_NEEDED in " + name)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk")
    parser.add_argument("--kind", choices=("worker", "supervisor"), default="worker")
    args = parser.parse_args()
    for name, deps in sorted(verify_apk(args.apk, args.kind).items()):
        print("ELF16K_OK", name, "DT_NEEDED", ",".join(sorted(deps)))


if __name__ == "__main__":
    main()
