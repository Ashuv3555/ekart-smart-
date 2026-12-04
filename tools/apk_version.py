"""APK version reader - binary AndroidManifest.xml (AXML) se versionCode /
versionName / package name nikalta hai (pure Python, koi tool nahi chahiye).

Isse admin web panel me APK upload karte hi version khud detect ho jata
hai - haath se likhne ki zaroorat nahi.

Use:
    from tools.apk_version import apk_info
    print(apk_info(r"C:\\path\\app.apk"))
"""
import os
import struct
import zipfile

# ── AXML constants ───────────────────────────────────────────────────────
CHUNK_AXML = 0x00080003
CHUNK_STRING_POOL = 0x001C0001
CHUNK_XML_START_ELEMENT = 0x00100102

TYPE_NULL = 0x00
TYPE_REFERENCE = 0x01
TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10
TYPE_INT_HEX = 0x11
TYPE_INT_BOOLEAN = 0x12


def _u16(data, off):
    return struct.unpack_from("<H", data, off)[0]


def _u32(data, off):
    return struct.unpack_from("<I", data, off)[0]


def _parse_string_pool(data, off):
    """String pool chunk -> (strings list, chunk end offset)."""
    strings = []
    header_size = _u16(data, off + 2)
    chunk_size = _u32(data, off + 4)
    string_count = _u32(data, off + 8)
    flags = _u32(data, off + 16)
    strings_start = _u32(data, off + 20)
    is_utf8 = bool(flags & (1 << 8))
    offsets = []
    base = off + 28
    for i in range(string_count):
        offsets.append(_u32(data, base + i * 4))
    abs_start = off + strings_start
    for o in offsets:
        p = abs_start + o
        try:
            if is_utf8:
                # UTF-8: 2 length fields (chars, then bytes)
                n1 = data[p]
                p += 1
                if n1 & 0x80:
                    p += 1
                n2 = data[p]
                p += 1
                if n2 & 0x80:
                    n2 = ((n2 & 0x7F) << 8) | data[p]
                    p += 1
                s = data[p:p + n2].decode("utf-8", "replace")
            else:
                n = _u16(data, p)
                p += 2
                if n & 0x8000:
                    n = ((n & 0x7FFF) << 16) | _u16(data, p)
                    p += 2
                s = data[p:p + n * 2].decode("utf-16-le", "replace")
        except Exception:
            s = ""
        strings.append(s)
    return strings, off + chunk_size


def _typed_value(data, off):
    """Typed value chunk -> (type, data)."""
    size = _u16(data, off)
    res0 = data[off + 2]
    dtype = data[off + 3]
    value = _u32(data, off + 4)
    return dtype, value, size


def parse_manifest(xml_bytes):
    """Binary AndroidManifest.xml -> dict of manifest attributes."""
    out = {}
    if len(xml_bytes) < 8:
        return out
    magic = _u32(xml_bytes, 0)
    if magic != CHUNK_AXML:
        return out
    off = 8
    strings = []
    end = len(xml_bytes)
    while off + 8 <= len(xml_bytes):
        ctype = _u32(xml_bytes, off)
        header_size = _u16(xml_bytes, off + 2)
        chunk_size = _u32(xml_bytes, off + 4)
        if chunk_size <= 0:
            break
        if ctype == CHUNK_STRING_POOL:
            strings, _ = _parse_string_pool(xml_bytes, off)
        elif ctype == CHUNK_XML_START_ELEMENT:
            name_idx = _u32(xml_bytes, off + 20)
            attr_start = _u16(xml_bytes, off + 24)
            attr_size = _u16(xml_bytes, off + 26)
            attr_count = _u16(xml_bytes, off + 28)
            base = off + 16 + attr_start
            tag = strings[name_idx] if name_idx < len(strings) else ""
            attrs = {}
            for i in range(attr_count):
                a = base + i * attr_size
                if a + 20 > len(xml_bytes):
                    break
                aname = _u32(xml_bytes, a + 4)
                raw_idx = _u32(xml_bytes, a + 8)
                dtype, value, _sz = _typed_value(xml_bytes, a + 12)
                key = strings[aname] if aname < len(strings) else ""
                raw = ""
                if raw_idx != 0xFFFFFFFF and raw_idx < len(strings):
                    raw = strings[raw_idx]
                if dtype == TYPE_STRING:
                    val = raw or (strings[value] if value < len(strings) else "")
                elif dtype in (TYPE_INT_DEC, TYPE_INT_HEX):
                    val = value
                elif dtype == TYPE_INT_BOOLEAN:
                    val = bool(value)
                elif dtype == TYPE_REFERENCE:
                    val = "@0x%08X" % value
                else:
                    val = raw or value
                attrs[key] = val
            if tag == "manifest":
                out = attrs
                break
        off += chunk_size
        if off >= end:
            break
    return out


def apk_info(path):
    """APK file -> {package, version_code, version_name, label?}

    Binary manifest parse na hua to version_code 0 return hota hai
    (admin form me manually daalna padega).
    """
    res = {"path": path, "package": "", "version_code": 0,
           "version_name": "", "ok": False}
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("AndroidManifest.xml")
    except Exception as e:
        res["error"] = "could not read the APK: %s" % e
        return res
    attrs = parse_manifest(xml)
    if not attrs:
        res["error"] = "the manifest could not be parsed"
        return res
    res["package"] = str(attrs.get("package") or "")
    try:
        res["version_code"] = int(attrs.get("versionCode") or 0)
    except Exception:
        res["version_code"] = 0
    res["version_name"] = str(attrs.get("versionName") or "")
    res["ok"] = True
    return res


def file_sha256(path, chunk=1024 * 1024):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        print(p, apk_info(p))
