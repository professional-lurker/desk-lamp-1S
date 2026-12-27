"""Wi-Fi networks near this PC, and whether the lamp could join them. The lamp can't list networks itself."""
import ctypes
import struct
import time
import xml.etree.ElementTree as ET
from ctypes import POINTER, byref, c_int, c_long, c_ubyte, c_uint32, c_uint64, c_ushort, c_void_p, c_wchar


class WifiError(Exception):
    pass


class _Interface(ctypes.Structure):
    _fields_ = [("guid", c_ubyte * 16), ("name", c_wchar * 256), ("state", c_int)]


class _Bss(ctypes.Structure):
    _fields_ = [("ssid_len", c_uint32), ("ssid", c_ubyte * 32), ("phy", c_uint32), ("bssid", c_ubyte * 6), ("kind", c_int),
                ("phy_type", c_int), ("rssi", c_long), ("quality", c_uint32), ("in_region", c_ubyte), ("beacon", c_ushort),
                ("time", c_uint64), ("host_time", c_uint64), ("capability", c_ushort), ("freq", c_uint32),
                ("rate_len", c_uint32), ("rates", c_ushort * 126), ("ie_offset", c_uint32), ("ie_size", c_uint32)]


def security(ies, private):
    """"open", "password", "wpa3" (WPA3 only), "login" (needs a user name) or "old" (WEP), from the beacon."""
    kinds, i = set(), 0
    while i + 2 <= len(ies):
        tag, body = ies[i], ies[i + 2:i + 2 + ies[i + 1]]
        i += 2 + ies[i + 1]
        if tag == 221 and body[:4] == b"\x00\x50\xf2\x01":      # the older WPA element
            body = body[4:]
        elif tag != 48:                                          # RSN: WPA2 and WPA3
            continue
        try:
            at = 6
            at += 2 + 4 * struct.unpack_from("<H", body, at)[0]
            count = struct.unpack_from("<H", body, at)[0]
            kinds |= {body[at + 2 + 4 * n + 3] for n in range(count)}
        except (struct.error, IndexError):
            kinds.add(2)
    if kinds & {2, 4, 6}:
        return "password"
    if kinds & {8, 9, 24, 25}:
        return "wpa3"
    if kinds & {1, 3, 5, 11, 12, 13}:
        return "login"
    if kinds:
        return "wpa3"                                            # 18: encrypted open networks, also new
    return "old" if private else "open"


def saved_key(ssid):
    """The password Windows saved for this network, "" if the network is open, or None if Windows has none to give."""
    try:
        api = ctypes.WinDLL("wlanapi", winmode=0x800)
    except OSError:
        return None
    api.WlanOpenHandle.argtypes = [c_uint32, c_void_p, POINTER(c_uint32), POINTER(c_void_p)]
    api.WlanEnumInterfaces.argtypes = [c_void_p, c_void_p, POINTER(c_void_p)]
    api.WlanGetProfileList.argtypes = [c_void_p, c_void_p, c_void_p, POINTER(c_void_p)]
    api.WlanGetProfile.argtypes = [c_void_p, c_void_p, ctypes.c_wchar_p, c_void_p, POINTER(c_void_p), POINTER(c_uint32), c_void_p]
    api.WlanFreeMemory.argtypes, api.WlanFreeMemory.restype = [c_void_p], None
    api.WlanCloseHandle.argtypes = [c_void_p, c_void_p]
    handle, found, version = c_void_p(), c_void_p(), c_uint32()
    if api.WlanOpenHandle(2, None, byref(version), byref(handle)):
        return None

    def read(guid, name, flags):
        text, flags = c_void_p(), c_uint32(flags)
        if api.WlanGetProfile(handle, guid, name, None, byref(text), byref(flags), None):
            return None
        try:
            return ET.fromstring(ctypes.wstring_at(text.value))
        except ET.ParseError:
            return None
        finally:
            api.WlanFreeMemory(text)

    def value(xml, name):
        return next((e.text or "" for e in xml.iter() if e.tag.rpartition("}")[2] == name), None)

    try:
        if api.WlanEnumInterfaces(handle, None, byref(found)):
            return None
        n = c_uint32.from_address(found.value).value
        cards = [bytes(c.guid) for c in (_Interface * n).from_address(found.value + 8)]
        api.WlanFreeMemory(found)
        for guid in cards:
            listed = c_void_p()
            if api.WlanGetProfileList(handle, guid, None, byref(listed)):
                continue
            # each entry: a name of 256 characters, then flags
            names = [ctypes.wstring_at(listed.value + 8 + k * 516) for k in range(c_uint32.from_address(listed.value).value)]
            api.WlanFreeMemory(listed)
            for name in sorted(names, key=lambda v: v != ssid):
                xml = read(guid, name, 0)
                ids = [e for e in xml.iter() if e.tag.rpartition("}")[2] == "SSID"] if xml is not None else []
                if ssid not in [value(e, "name") for e in ids]:
                    continue
                if value(xml, "authentication") == "open" and value(xml, "encryption") == "none":
                    return ""
                xml = read(guid, name, 4)         # 4 = with the key in plain text, if this user may see it
                key = value(xml, "keyMaterial") if xml is not None else None
                if key and value(xml, "protected") == "false" and value(xml, "keyType") == "passPhrase" and 8 <= len(key) <= 63:
                    return key
        return None
    finally:
        api.WlanCloseHandle(handle, None)


def access_points(wait=3.5):
    """Scan now and return every access point as {ssid, bssid, rssi, ghz, security}."""
    try:
        api = ctypes.WinDLL("wlanapi", winmode=0x800)  # from System32 only
    except OSError:
        raise WifiError("This PC has no Wi-Fi, so it can't look for networks.")
    api.WlanOpenHandle.argtypes = [c_uint32, c_void_p, POINTER(c_uint32), POINTER(c_void_p)]
    api.WlanEnumInterfaces.argtypes = [c_void_p, c_void_p, POINTER(c_void_p)]
    api.WlanScan.argtypes = [c_void_p, c_void_p, c_void_p, c_void_p, c_void_p]
    api.WlanGetNetworkBssList.argtypes = [c_void_p, c_void_p, c_void_p, c_int, c_int, c_void_p, POINTER(c_void_p)]
    api.WlanFreeMemory.argtypes, api.WlanFreeMemory.restype = [c_void_p], None
    api.WlanCloseHandle.argtypes = [c_void_p, c_void_p]
    handle, found, version = c_void_p(), c_void_p(), c_uint32()
    if api.WlanOpenHandle(2, None, byref(version), byref(handle)):
        raise WifiError("This PC has no Wi-Fi, so it can't look for networks.")
    try:
        cards = []
        if not api.WlanEnumInterfaces(handle, None, byref(found)):
            n = c_uint32.from_address(found.value).value
            cards = [bytes(c.guid) for c in (_Interface * n).from_address(found.value + 8)]
            api.WlanFreeMemory(found)
        if not cards:
            raise WifiError("This PC has no Wi-Fi, so it can't look for networks.")
        for guid in cards:
            api.WlanScan(handle, guid, None, None, None)
        time.sleep(wait)
        out, codes = [], []
        for guid in cards:
            listed = c_void_p()
            codes.append(api.WlanGetNetworkBssList(handle, guid, None, 3, 0, None, byref(listed)))
            if codes[-1]:
                continue
            count = c_uint32.from_address(listed.value + 4).value
            for k in range(count):
                at = listed.value + 8 + k * ctypes.sizeof(_Bss)
                b = _Bss.from_address(at)
                ies = ctypes.string_at(at + b.ie_offset, b.ie_size)
                try:
                    name = bytes(b.ssid[:b.ssid_len]).decode()
                except UnicodeDecodeError:
                    continue
                if name.strip("\0 "):
                    out.append({"ssid": name, "bssid": ":".join(f"{v:02X}" for v in b.bssid), "rssi": b.rssi,
                                "ghz": 2.4 if b.freq < 3_000_000 else 5 if b.freq < 5_925_000 else 6,
                                "security": security(ies, b.capability & 16)})
            api.WlanFreeMemory(listed)
        if all(codes):
            raise WifiError("Windows is hiding nearby Wi-Fi from this app. In Settings, Privacy & security, Location, turn on "
                            "Location services and access for desktop apps, then scan again." if 5 in codes else
                            "Turn on this PC's Wi-Fi, then scan again.")
        return out
    finally:
        api.WlanCloseHandle(handle, None)


def networks(points):
    """One entry per name: the strongest access point the lamp could use, or why it can't use any."""
    out = {}
    for p in points:
        why = "" if p["ghz"] == 2.4 and p["security"] in ("open", "password") else (
            "No 2.4 GHz signal seen" if p["ghz"] != 2.4 else
            {"wpa3": "WPA3 only", "login": "Needs a user name", "old": "Old WEP security"}[p["security"]])
        # usable first, then the 2.4 GHz reason (it says more than the band does), then the stronger signal. A protected
        # network wins over an open one of the same name, however strong: that is how a fake copy would look.
        rank = (not why, p["ghz"] == 2.4, p["security"] != "open", p["rssi"])
        if p["ssid"] not in out or rank > out[p["ssid"]][0]:
            out[p["ssid"]] = (rank, {"ssid": p["ssid"], "rssi": p["rssi"], "locked": p["security"] != "open", "why": why})
    return [n for rank, n in sorted(out.values(), key=lambda v: (v[0][0], v[0][3]), reverse=True)]
