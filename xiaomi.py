"""Xiaomi side of the lamp: QR sign-in to fetch the lamp's local key, then local (LAN) commands.

Signing in happens on Xiaomi's own page. Only the lamp's key is kept; the account session is thrown away, unless the
user turns on "Control from anywhere". Then it is kept, encrypted for this Windows user, and used only while this PC is
on a different network from the lamp.
"""
import base64
import ctypes
import hashlib
import hmac
import http.client
import http.cookiejar
import json
import os
import re
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import vault

KEY_FILE = Path.home() / ".desk-lamp" / "xiaomi.json"
CLOUD_FILE = KEY_FILE.with_name("anywhere.bin")
REGIONS = ["in", "sg", "de", "us", "ru", "i2", "tw", "cn"]
AGENT = "Android-7.1.1-1.0.0-ONEPLUS A3010-136-APP-MI_APP_STORE"


class XiaomiError(Exception):
    pass


# ---------- account: only used once, to fetch the key ----------
def trusted(url):
    """Return the address if it is Xiaomi's over HTTPS. Anything else, such as file: or http:, is refused."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or not ("." + (u.hostname or "")).endswith((".xiaomi.com", ".mi.com")):
        raise XiaomiError("Xiaomi's sign-in pointed to an unexpected address, so it was stopped.")
    return url


class SafeRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, trusted(newurl))


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None      # calls carry the session, so they go to the address they were meant for or nowhere


class SignedOut(XiaomiError):
    def __init__(self):
        super().__init__("Xiaomi has signed you out. Sign in again under Control from anywhere, in settings.")


class Account:
    """A signed-in session that can call Xiaomi's servers."""

    def __init__(self, user, secret, token):
        self.user, self.secret, self.token = user, secret, token

    def call(self, region, path, data, timeout=20):
        url = f"https://{'' if region == 'cn' else region + '.'}api.io.mi.com/app{path}"
        nonce = base64.b64encode(os.urandom(8) + int(time.time() / 60).to_bytes(4, "big")).decode()
        signed = base64.b64encode(hashlib.sha256(base64.b64decode(self.secret) + base64.b64decode(nonce)).digest()).decode()

        def sign(params):
            parts = ["POST", path] + [f"{k}={v}" for k, v in params.items()] + [signed]
            return base64.b64encode(hashlib.sha1("&".join(parts).encode()).digest()).decode()

        params = {"data": json.dumps(data, separators=(",", ":"))}
        params["rc4_hash__"] = sign(params)
        params = {k: base64.b64encode(rc4(signed, v.encode())).decode() for k, v in params.items()}
        params.update(signature=sign(params), ssecurity=self.secret, _nonce=nonce)
        cookies = {"userId": self.user, "yetAnotherServiceToken": self.token, "serviceToken": self.token,
                   "locale": "en_GB", "timezone": "GMT+00:00", "is_daylight": "0", "dst_offset": "0",
                   "channel": "MI_APP_STORE"}
        request = urllib.request.Request(url, urllib.parse.urlencode(params).encode(), {
            "User-Agent": AGENT, "Accept-Encoding": "identity", "Content-Type": "application/x-www-form-urlencoded",
            "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2", "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())})
        try:
            with urllib.request.build_opener(NoRedirects).open(request, timeout=timeout) as r:
                body = r.read(5_000_000)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise SignedOut from None
            raise XiaomiError(f"Xiaomi's servers had a problem ({e.code}). Try again in a moment.") from None
        try:
            reply = json.loads(body if body[:1] == b"{" else rc4(signed, base64.b64decode(body)))
        except ValueError:
            raise XiaomiError("Xiaomi's servers sent an answer this app couldn't read.") from None
        if isinstance(reply, dict) and "auth err" in str(reply.get("message")).lower():
            raise SignedOut
        return reply if isinstance(reply, dict) else {}


class SignIn:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), SafeRedirects())
        self.web.addheaders = [("User-Agent", AGENT)]

    def _json(self, url, timeout=20):
        with self.web.open(trusted(url), timeout=timeout) as r:
            return json.loads(r.read(1_000_000).decode().replace("&&&START&&&", "", 1))

    def start(self):
        """Return (qr_png_bytes, sign_in_url)."""
        r = self._json("https://account.xiaomi.com/longPolling/loginUrl?" + urllib.parse.urlencode({
            "_qrsize": 480, "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue", "callback": "https://sts.api.io.mi.com/sts",
            "_hasLogo": "false", "sid": "xiaomiio", "serviceParam": "", "_locale": "en_GB",
            "_dc": int(time.time() * 1000)}))
        if "lp" not in r:
            raise XiaomiError("Xiaomi did not offer a QR sign-in.")
        self.poll, self.seconds = trusted(r["lp"]), max(10, min(600, int(r.get("timeout", 300))))
        with self.web.open(trusted(r["qr"]), timeout=20) as image:
            return image.read(2_000_000), trusted(r["loginUrl"])

    def wait(self):
        """Block until the code is scanned. Returns False if it expired."""
        try:
            r = self._json(self.poll, timeout=self.seconds + 5)
        except (OSError, http.client.HTTPException):
            return False         # expired, or this PC changed networks while waiting
        if not r.get("ssecurity"):
            return False
        self.user, self.secret = str(r["userId"]), r["ssecurity"]
        self.web.open(trusted(r["location"]), timeout=20).close()
        self.token = next((c.value for c in self.jar if c.name == "serviceToken"), None)
        if not self.token:
            raise XiaomiError("Xiaomi accepted the sign-in but did not open a session. Try again.")
        return True

    def account(self):
        return Account(self.user, self.secret, self.token)

    def lamp_key(self, did):
        """Ask each Xiaomi region for this one lamp, the one it was in last time first, and return its local key."""
        try:
            last = vault.load(KEY_FILE).get("region")
        except (OSError, ValueError):
            last = None
        problems, account = [], self.account()
        for region in sorted(REGIONS, key=lambda r: r != last):
            try:
                r = account.call(region, "/home/device_list", {"dids": [str(did)]}, 8)
            except (OSError, ValueError, XiaomiError) as e:
                problems.append(f"{region}: {type(e).__name__}")
                continue
            for d in (r.get("result") or {}).get("list") or []:
                if str(d.get("did")) == str(did) and re.fullmatch("[0-9a-fA-F]{32}", str(d.get("token"))):
                    return {"did": str(did), "token": d["token"], "region": region, "model": d.get("model")}
        detail = f" ({', '.join(problems)})" if problems else ""
        raise XiaomiError("That Xiaomi account doesn't have this lamp. Use the account from your Mi Home app." + detail)


def rc4(key, data):
    key, s, j = base64.b64decode(key), list(range(256)), 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 255
        s[i], s[j] = s[j], s[i]
    out, i, j = bytearray(), 0, 0
    for byte in bytes(1024) + data:       # Xiaomi discards the first 1024 bytes of the stream
        i = (i + 1) & 255
        j = (j + s[i]) & 255
        s[i], s[j] = s[j], s[i]
        out.append(byte ^ s[(s[i] + s[j]) & 255])
    return bytes(out[1024:])


def save_key(key):
    vault.save(KEY_FILE, key)


# ---------- control from anywhere: the same commands, through Xiaomi's servers ----------
class Cloud:
    """The saved session. `homes` are the networks where the lamp has answered directly."""

    def __init__(self):
        self.lock, self.saved = threading.RLock(), None
        try:
            data = vault.load(CLOUD_FILE)
            if all(isinstance(data[k], str) for k in ("user", "secret", "token", "did", "region")) and data["region"] in REGIONS:
                self.saved = data
        except (OSError, ValueError, KeyError, TypeError):
            pass         # not turned on, or made by another Windows user

    @property
    def ready(self):
        return self.saved is not None

    @property
    def homes(self):
        return (self.saved or {}).get("homes", [])

    def _write(self):
        vault.save(CLOUD_FILE, self.saved)

    def turn_on(self, account, key):
        with self.lock:
            homes = self.homes if self.ready and self.saved["did"] == key["did"] else []
            self.saved = {"user": account.user, "secret": account.secret, "token": account.token,
                          "did": key["did"], "region": key["region"], "homes": homes}
            self._write()

    def turn_off(self):
        with self.lock:
            CLOUD_FILE.unlink(missing_ok=True)
            self.saved = None

    def set_homes(self, homes):
        with self.lock:
            if self.ready and homes != self.homes:
                self.saved["homes"] = homes[-8:]
                self._write()

    def _call(self, path, data):
        saved = self.saved
        if not saved:
            raise XiaomiError("Control from anywhere is off.")
        try:
            return Account(saved["user"], saved["secret"], saved["token"]).call(saved["region"], path, data, 10)
        except OSError:
            raise XiaomiError("Can't reach Xiaomi's servers. Check this PC's internet connection.") from None

    def send(self, method, params=()):
        r = self._call(f"/home/rpc/{int((self.saved or {}).get('did', 0))}",
                       {"id": 1, "method": method, "params": params if isinstance(params, dict) else list(params)})
        if r.get("code", 0) == 0 and "result" in r:
            return r["result"]
        reason = str(r.get("message") or (r.get("error") or {}))[:120]
        if "offline" in reason.lower():
            raise XiaomiError("The lamp is offline. Check that it's plugged in and its Wi-Fi is working.")
        raise XiaomiError(f"Xiaomi's servers couldn't do that ({reason}).")

    def info(self):
        """What miIO.info says, as far as the servers know it."""
        did = (self.saved or {}).get("did")
        found = (self._call("/home/device_list", {"dids": [did]}).get("result") or {}).get("list") or []
        d = next((d for d in found if str(d.get("did")) == did), {})
        return {"ap": {"ssid": d.get("ssid"), "rssi": d.get("rssi"), "bssid": d.get("bssid")}, "netif": {"localIp": d.get("localip")},
                "mac": d.get("mac"), "model": d.get("model"), "fw_ver": (d.get("extra") or {}).get("fw_version")}


def network():
    """A fingerprint of the network this PC is on, from its router. None if there is none or it can't be told."""
    route, mac, size = (ctypes.c_uint32 * 14)(), (ctypes.c_ubyte * 8)(), ctypes.c_uint32(6)
    ip = ctypes.WinDLL("iphlpapi", winmode=0x800)
    if ip.GetBestRoute(0x08080808, 0, route) or not route[3]:      # only looks up the route; sends nothing there
        return None
    if ip.SendARP(route[3], 0, mac, ctypes.byref(size)) or size.value != 6:
        return None
    return hashlib.sha256(bytes(mac[:6]) + route[3].to_bytes(4, "little")).hexdigest()[:24]


class Route:
    """Decides between talking to the lamp directly and going through the servers.

    Direct always wins. The servers are used only when the lamp doesn't answer and this PC is on a network
    where it never has. On the lamp's own network a silent lamp is just off, so nothing is sent to Xiaomi.
    The user can overrule this with `choice`: "auto", "direct" or "cloud".
    """

    def __init__(self, cloud, address, changed=lambda away: None, look=lambda: None):
        self.cloud, self.address, self.changed, self.look = cloud, address, changed, look
        self.away, self.looked, self.nudge, self.first = False, None, threading.Event(), threading.Event()
        self.checking, self.choice = threading.Lock(), "auto"
        self.private = lambda: False      # is the lamp on this PC's own network? Then the Wi-Fi around says nothing about it

    def near(self, net):
        """Is it really our lamp at the saved address? Checked with its key on a network that isn't known yet."""
        try:
            ip = self.address()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((ip, 54321))
                for left in (2, 1, 0):
                    try:
                        did = int.from_bytes(greet(s, .5)[8:12], "big")
                        break
                    except (socket.timeout, ConnectionResetError):
                        if not left:
                            return False
            if str(did) != self.cloud.saved["did"]:
                return False
            if net not in self.cloud.homes:
                Local(ip, vault.load(KEY_FILE)["token"]).send("get_prop", ["power"], 1, 2)
            return True
        except (OSError, ValueError, KeyError, TypeError, XiaomiError):
            return False

    def check(self):
        with self.checking:
            if not self.cloud.ready or self.choice == "direct":
                away = False
            elif self.choice == "cloud":
                away = True
            elif self.private():
                away = False
            else:
                net = network()
                if self.near(net):
                    away = False
                    if net and net not in self.cloud.homes and net == network():      # not if it changed meanwhile
                        self.cloud.set_homes(self.cloud.homes + [net])
                elif net is None:
                    away = self.away                # between networks: wait and see
                else:
                    away = net not in self.cloud.homes
                    if away and self.looked != net:   # the lamp may be here under a new address
                        self.looked = net
                        threading.Thread(target=self.look, daemon=True).start()
            if not away:
                self.looked = None
            moved, self.away = away != self.away, away
        self.first.set()
        if moved:
            self.changed(away)

    def watch(self):
        while True:
            try:
                self.check()
            except Exception:
                self.first.set()      # never let one bad check end the watching
            self.nudge.wait(4 if self.cloud.ready else None)
            self.nudge.clear()

    def is_away(self):
        self.first.wait(4)
        return self.away


# ---------- local commands (miIO over UDP 54321) ----------
HELLO = bytes.fromhex("21310020") + b"\xff" * 28


def packets(s, timeout):
    """Yield what arrives until the time is up, however much that is, then raise socket.timeout."""
    end = time.monotonic() + timeout
    while (left := end - time.monotonic()) > 0:
        s.settimeout(left)
        yield s.recv(65535)
    raise socket.timeout


def greet(s, timeout):
    s.send(HELLO)
    return next(p for p in packets(s, timeout) if len(p) == 32 and p[:2] == HELLO[:2])


class Local:
    def __init__(self, ip, token):
        self.address, self.token, self.id = (ip, 54321), bytes.fromhex(token), int(time.time()) % 9000
        key = hashlib.md5(self.token).digest()
        self.key, self.iv = key, hashlib.md5(key + self.token).digest()

    def _cipher(self):
        return Cipher(algorithms.AES(self.key), modes.CBC(self.iv))

    def encrypt(self, data):
        pad = padding.PKCS7(128).padder()
        e = self._cipher().encryptor()
        return e.update(pad.update(data) + pad.finalize()) + e.finalize()

    def decrypt(self, data):
        d = self._cipher().decryptor()
        un = padding.PKCS7(128).unpadder()
        return un.update(d.update(data) + d.finalize()) + un.finalize()

    def open(self, reply):
        """Decrypt a reply, or return None if it is damaged or was not made with the lamp's key."""
        if len(reply) <= 32 or not hmac.compare_digest(hashlib.md5(reply[:16] + self.token + reply[32:]).digest(), reply[16:32]):
            return None
        try:
            r = json.loads(self.decrypt(reply[32:]).rstrip(b"\0"))
        except ValueError:
            return None
        return r if isinstance(r, dict) else None

    def send(self, method, params=(), timeout=3, tries=3):
        """Send one command and return its result. Raises XiaomiError with the lamp's own message."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(self.address)      # the system then drops packets from any other machine
            for _ in range(tries):
                try:
                    hello = greet(s, timeout)
                    self.id += 1
                    body = self.encrypt(json.dumps({"id": self.id, "method": method, "params": params if isinstance(params, dict) else list(params)}).encode() + b"\0")
                    head = struct.pack(">HHI4sI", 0x2131, 32 + len(body), 0, hello[8:12], struct.unpack(">I", hello[12:16])[0] + 1)
                    s.send(head + hashlib.md5(head + self.token + body).digest() + body)
                    r = next(r for r in map(self.open, packets(s, timeout)) if r and r.get("id") == self.id)
                except (socket.timeout, ConnectionResetError):
                    continue
                if "error" in r:
                    e = r["error"]
                    raise XiaomiError(str(e.get("message", e) if isinstance(e, dict) else e)[:200])
                return r.get("result")
        raise XiaomiError("The lamp didn't answer. It may be offline, or its Xiaomi key may have changed.")


# ---------- the lamp's extra features ----------
CANDLE = ("800,2,2700,50,800,2,2700,30,1200,2,2700,80,800,2,2700,60,1200,2,2700,90,"
          "2400,2,2700,50,1200,2,2700,80,800,2,2700,60,400,2,2700,70")
TWINKLE = "700,2,4000,90,500,2,4000,35,900,2,4000,70,400,2,4000,25,800,2,4000,100,600,2,4000,45"
FLASH = "500,2,5000,100,500,2,5000,5"
# Steady modes and Candle use the values Mi Home sets; Twinkle and Flash are this app's own versions.
MODES = {
    "reading": ["ct", 4000, 100], "night": ["ct", 4000, 40], "pc": ["ct", 2700, 30], "concentrate": ["ct", 5000, 100],
    "twinkle": ["cf", 0, 0, TWINKLE], "candle": ["cf", 0, 0, CANDLE], "flash": ["cf", 6, 0, FLASH],
}
# Steady modes the knob's double click can switch to, under the names Mi Home uses.
SCENES = {"reading": "Reading", "night": "Night Reading", "pc": "PC mode", "concentrate": "Concentration"}
REST_STEPS = 10


def focus_flow(work, rest, bright, kelvin):
    """Steady light while working, then a slow warm breathing light. It runs on the lamp, not on the PC."""
    step = rest * 60_000 // REST_STEPS
    breathe = ",".join(f"{step},2,2700,{10 if i % 2 else 45}" for i in range(REST_STEPS))
    return f"1000,2,{kelvin},{bright},{work * 60_000 - 1000},7,0,0,{breathe}"


class Extras:
    """Everything beyond on/off, brightness and colour. Needs the key saved by the Xiaomi sign-in."""

    def __init__(self, address):
        self.address, self.lock, self.link = address, threading.Lock(), None
        self.cloud, self.away, self.was_on = None, lambda: False, False

    @property
    def ready(self):
        return KEY_FILE.exists()

    def send(self, method, params=(), timeout=2, tries=2):
        if not self.ready:
            raise XiaomiError("Connect your Xiaomi account first.")
        if self.away():
            return self.cloud.send(method, params)
        try:
            token = str(vault.load(KEY_FILE)["token"])
        except (OSError, ValueError, KeyError):
            raise XiaomiError("The saved Xiaomi key can't be read. The key may have changed users or been damaged. Sign in again.") from None
        ip = self.address()
        with self.lock:
            if not self.link or self.link.address[0] != ip or self.link.token.hex() != token:
                self.link = Local(ip, token)
            return self.link.send(method, params, timeout, tries)

    def props(self, *names, **options):
        return dict(zip(names, map(str, self.send("get_prop", names, **options))))

    def glance(self):
        """The few values the main screen needs."""
        return self._glance(self.props("flowing", "flow_params", "delayoff", timeout=.8, tries=1))

    def status(self):
        """Everything the main screen needs, for when the HomeKit connection can't be used."""
        p = self.props("power", "bright", "ct", "flowing", "flow_params", "delayoff")
        self.was_on = p["power"] == "on"
        return {"on": self.was_on, "brightness": int(p["bright"]), "mired": 1_000_000 / max(1, int(p["ct"])), **self._glance(p)}

    def set(self, on=None, brightness=None, kelvin=None):
        """The same for changes. One command wherever one will do, because each is a trip to the servers."""
        bright = None if brightness is None else max(1, min(100, round(brightness)))
        warmth = None if kelvin is None else max(2600, min(5000, round(kelvin)))
        if on is False:
            self.send("set_power", ["off", "smooth", 300])
        elif bright and warmth:
            self.send("set_scene", ["ct", warmth, bright])
        else:
            if on and not (self.was_on and (bright or warmth)):
                self.send("set_power", ["on", "smooth", 300])
            if bright:
                self.send("set_bright", [bright, "smooth", 300])
            if warmth:
                self.send("set_ct_abx", [warmth, "smooth", 300])
        if on is not None:
            self.was_on = on

    @staticmethod
    def _glance(p):
        flow = p["flow_params"].split(",", 2)[2] if p["flowing"] == "1" and p["flow_params"].count(",") > 2 else ""
        name = next((n for n, m in MODES.items() if m[0] == "cf" and m[3] == flow), "focus" if ",7,0,0," in flow else "")
        return {"flow": flow, "mode": name, "timer": int(p["delayoff"] or 0)}

    def details(self):
        p = self.props("save_state", "kid_mode", "skey_act", "skey_delay_tm", "skey_scene_id", "delayoff")
        i = self.cloud.info() if self.away() else self.send("miIO.info")
        ap, net = i.get("ap", {}), i.get("netif", {})
        try:
            scene = base64.b64decode(p["skey_scene_id"]).decode()
        except ValueError:
            scene = ""
        knob, label = {
            "0": ("focus", "Focus mode"),
            "1": (f"delay:{p['skey_delay_tm']}", f"Turn off after {p['skey_delay_tm']} min"),
            "2": (next((k for k, n in SCENES.items() if n == scene), "other"), scene or "A light scene"),
        }.get(p["skey_act"], ("other", "Unknown"))
        return {"recover": p["save_state"] == "1", "child": p["kid_mode"] == "1", "knob": knob, "knob_label": label,
                "timer": int(p["delayoff"] or 0),
                "net": {"ssid": ap.get("ssid"), "rssi": ap.get("rssi"), "bssid": ap.get("bssid"), "channel": ap.get("primary"),
                        "mac": i.get("mac"), "ip": net.get("localIp"), "gateway": net.get("gw"),
                        "firmware": i.get("fw_ver"), "model": i.get("model"), "uptime": i.get("life")}}

    def mode(self, name):
        self.send("set_scene", MODES[name])

    def focus(self, work, rest):
        work, rest = max(1, min(180, int(work))), max(1, min(60, int(rest)))
        p = self.props("bright", "ct")
        self.send("set_scene", ["cf", 0, 0, focus_flow(work, rest, max(1, int(p["bright"])), int(p["ct"]))])

    def stop(self):
        self.send("stop_cf", timeout=.8)      # a power press waits for this

    def timer(self, minutes):
        minutes = max(0, min(120, int(minutes)))
        self.send("cron_add", [0, minutes]) if minutes else self.send("cron_del", [0])

    def option(self, name, on):
        self.send("set_ps", [{"recover": "cfg_save_state", "child": "cfg_kidmode"}[name], "1" if on else "0"])

    def knob(self, action):
        """Choose what a double click does: "focus", "delay:<minutes>", "current" or one of SCENES."""
        if action == "focus":
            value = "0"
        elif action.startswith("delay:"):
            value = f"1|{max(1, min(180, int(action[6:])))}"
        else:
            if action == "current":
                p, name = self.props("ct", "bright"), "My light"
                kelvin, bright = int(p["ct"]), max(1, int(p["bright"]))
            else:
                (_, kelvin, bright), name = MODES[action], SCENES[action]
            value = f"2|{kelvin}|{bright}|{base64.b64encode(name.encode()).decode()}"
        self.send("set_ps", ["cfg_shortkey", value])

    def save_default(self):
        self.send("set_default")

    def move(self, ssid, password):
        """Send the lamp to another network. It drops off this one straight away."""
        if not ssid or len(ssid.encode()) > 32:
            raise XiaomiError("Enter the name of the Wi-Fi network.")
        if password and not 8 <= len(password) <= 63:
            raise XiaomiError("A Wi-Fi password has 8 to 63 characters. Leave it empty for an open network.")
        if self.away():
            raise XiaomiError("Moving the lamp needs the direct connection, on the same Wi-Fi as the lamp.")
        uid = self.send("miIO.info").get("uid", 0)      # keeps the lamp linked to the same Xiaomi account
        self.send("miIO.config_router", {"ssid": ssid, "passwd": password, "uid": uid}, tries=1)

    def did(self):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((self.address(), 54321))
                return int.from_bytes(greet(s, 1 if self.ready else 3)[8:12], "big")
        except OSError:
            pass
        try:             # away from the lamp: it was noted with the lamp's key
            return int(vault.load(KEY_FILE)["did"])
        except (OSError, ValueError, KeyError):
            raise XiaomiError("The first time, do this on the same Wi-Fi as the lamp.") from None


class Aside:
    """Asks for something in the background, one at a time, so that nothing else has to wait for the answer."""

    def __init__(self, ask, tell):
        self.ask, self.tell, self.turn, self.running = ask, tell, 0, threading.Lock()

    def outdated(self):
        """Something was just changed: an answer already on its way may describe how it was before."""
        self.turn += 1

    def start(self):
        if self.running.acquire(blocking=False):
            threading.Thread(target=self._run, args=(self.turn,), daemon=True).start()

    def _run(self, turn):
        try:
            answer = self.ask()
            if turn == self.turn:
                self.tell(answer)
        except Exception:
            pass      # asked again with the next status
        finally:
            self.running.release()
