"""Run with:  venv\\Scripts\\python -m unittest discover tests      No lamp, network or account is needed."""
import asyncio
import hashlib
import json
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hotspot
import lamp
import vault
import wifi
import xiaomi

KEY = "00112233445566778899aabbccddeeff"
MAC = "AABBCC001122"


class Folder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)


class Vault(Folder):
    def test_nothing_readable_on_disk(self):
        f = self.folder / "a.json"
        vault.save(f, {"token": KEY})
        self.assertNotIn(KEY.encode(), f.read_bytes())
        self.assertNotIn(b"token", f.read_bytes())
        self.assertEqual(vault.load(f), {"token": KEY})
        self.assertEqual([p.name for p in self.folder.iterdir()], ["a.json"])

    def test_old_plain_file_is_encrypted(self):
        f = self.folder / "a.json"
        f.write_text(json.dumps({"token": KEY}, indent=2), encoding="utf-8")
        vault.upgrade(f)
        self.assertNotIn(KEY.encode(), f.read_bytes())
        self.assertEqual(vault.load(f)["token"], KEY)

    def test_failed_upgrade_keeps_the_old_file(self):
        f = self.folder / "a.json"
        f.write_text('{"token": "x"}', encoding="utf-8")
        with mock.patch.object(vault, "dpapi", side_effect=OSError):
            vault.upgrade(f)
        self.assertEqual(f.read_text(encoding="utf-8"), '{"token": "x"}')
        self.assertEqual(len(list(self.folder.iterdir())), 1)

    def test_damage_is_noticed(self):
        f = self.folder / "a.json"
        vault.save(f, {"a": 1})
        raw = bytearray(f.read_bytes())
        raw[-20] ^= 1
        for bad in (bytes(raw), b"", b"[1]", b"{", b"\xff" * 40):
            f.write_bytes(bad)
            with self.assertRaises((OSError, ValueError)):
                vault.load(f)


class Pairing(Folder):
    def test_damaged_pairing_gives_a_readable_error(self):
        f = self.folder / "pairing.json"
        for bad in (b"junk", b"{}", b"[]"):
            f.write_bytes(bad)
            with self.assertRaises(lamp.LampError):
                lamp.Lamp(f)._load()

    def test_modes_from_a_hostile_file(self):
        good = {"id": "my-a", "name": "A\u202e<b>\n", "brightness": 900, "kelvin": 1}
        bad = [None, 5, {}, {**good, "id": "../x"}, {**good, "brightness": float("nan")}, {**good, "name": "\u200b"}]
        kept = lamp.clean_modes([good, *bad])
        self.assertEqual(kept, [{"id": "my-a", "name": "A<b>", "brightness": 100, "kelvin": 2600}])
        self.assertEqual(lamp.clean_modes({"not": "a list"}), [])

    def test_unproven_address_is_not_saved(self):
        """Anyone can claim to be the lamp. An address counts only after the key check in _connect."""
        f = self.folder / "pairing.json"
        vault.save(f, {"AccessoryPairingID": "x", "AccessoryIP": "10.0.0.1", "AccessoryPort": 80})
        device = lamp.Lamp(f)
        device._connect = mock.AsyncMock(side_effect=OSError)
        fake = mock.Mock(address="10.6.6.6", addresses=["10.6.6.6"], port=80)
        with mock.patch.object(lamp, "discover", mock.AsyncMock(return_value=fake)), self.assertRaises(OSError):
            asyncio.run(device._run(mock.AsyncMock()))
        self.assertEqual(vault.load(f)["AccessoryIP"], "10.0.0.1")


class Xiaomi(unittest.TestCase):
    def test_only_xiaomi_over_https(self):
        for url in ("https://account.xiaomi.com/a", "https://sts.api.io.mi.com/sts"):
            self.assertEqual(xiaomi.trusted(url), url)
        for url in ("http://account.xiaomi.com/", "file:///c:/x", "https://xiaomi.com.evil.net/", "https://evilxiaomi.com/",
                    "https://evil.net/?.mi.com", "https://account.xiaomi.com@evil.net/", "javascript:alert(1)", ""):
            with self.assertRaises(xiaomi.XiaomiError, msg=url):
                xiaomi.trusted(url)

    def test_forged_and_damaged_replies_are_ignored(self):
        def packet(link, body):
            body = link.encrypt(body)
            head = struct.pack(">HHI4sI", 0x2131, 32 + len(body), 0, b"\0\0\0\1", 1)
            return head + hashlib.md5(head + link.token + body).digest() + body
        ours, other = xiaomi.Local("127.0.0.1", KEY), xiaomi.Local("127.0.0.1", KEY[::-1])
        real = packet(ours, b'{"id":1,"result":["ok"]}\0')
        self.assertEqual(ours.open(real)["result"], ["ok"])
        self.assertIsNone(ours.open(packet(other, b'{"id":1,"result":["ok"]}')))
        self.assertIsNone(ours.open(packet(ours, b"[1]")))
        self.assertIsNone(ours.open(packet(ours, b"not json")))
        for i in range(0, len(real), 7):
            self.assertIsNone(ours.open(real[:i] + bytes([real[i] ^ 1]) + real[i + 1:]))
            self.assertIsNone(ours.open(real[:i]))

    def test_sessions_are_not_forwarded(self):
        self.assertIsNone(xiaomi.NoRedirects().redirect_request(None, None, 302, "", {}, "https://evil.net"))


class Aside(unittest.TestCase):
    def wait(self, aside):
        self.assertTrue(aside.running.acquire(timeout=2))
        aside.running.release()

    def test_nothing_waits_for_a_silent_answer(self):
        release, asked, told = threading.Event(), [], []
        aside = xiaomi.Aside(lambda: (asked.append(1), release.wait(5))[1], told.append)
        began = time.monotonic()
        for _ in range(5):
            aside.start()
        self.assertLess(time.monotonic() - began, .5)
        release.set()
        self.wait(aside)
        self.assertEqual((len(asked), told), (1, [True]))      # one at a time, however often it's asked

    def test_answers_from_before_a_change_are_dropped(self):
        release, told = threading.Event(), []
        aside = xiaomi.Aside(lambda: release.wait(5), told.append)
        aside.start()
        aside.outdated()
        release.set()
        self.wait(aside)
        self.assertEqual(told, [])

    def test_a_failure_does_not_stop_the_next_one(self):
        told, answers = [], iter([xiaomi.XiaomiError("silent"), "answer"])

        def ask():
            a = next(answers)
            if isinstance(a, Exception):
                raise a
            return a
        aside = xiaomi.Aside(ask, told.append)
        for _ in range(2):
            aside.start()
            self.wait(aside)
        self.assertEqual(told, ["answer"])


class Wifi(unittest.TestCase):
    def test_security_from_beacons(self):
        def rsn(kind):
            body = b"\1\0" + b"\0\x0f\xac\4" + b"\1\0" + b"\0\x0f\xac\4" + b"\1\0" + b"\0\x0f\xac" + bytes([kind])
            return bytes([48, len(body)]) + body
        self.assertEqual([wifi.security(rsn(k), 1) for k in (2, 8, 1)], ["password", "wpa3", "login"])
        self.assertEqual((wifi.security(b"", 0), wifi.security(b"", 1)), ("open", "old"))
        for n in range(24):                                  # cut short anywhere, it must not crash
            wifi.security(rsn(2)[:n], 1)
        wifi.security(b"\x30\xff\xff", 1)


class FakeWindows:
    def __init__(self):
        self.on, self.name, self.key, self.here = False, "", "", False

    def state(self):
        return self.on, self.name if self.on else ""

    def start(self, name, key):
        self.on, self.name, self.key = True, name, key

    def stop(self):
        self.on = False

    def clients(self):
        return {MAC: "192.168.137.5"} if self.on and self.here else {}


class NoWifiMode(Folder):
    INFO = {"mac": "AA:BB:CC:00:11:22", "ap": {"ssid": "Home"}}

    def make(self, seen=("Home",), key="homepass1"):
        self.windows, self.seen, self.moves = FakeWindows(), list(seen), []
        p = hotspot.Private(self.windows, self.folder / "n.bin", lambda ssid: key, lambda: [{"ssid": s} for s in self.seen])
        p.note(self.INFO)
        self.p = p
        return p

    def move(self, ssid, password):
        self.moves.append((ssid, password))
        self.windows.here = ssid != "Home"

    def silent(self):
        raise xiaomi.XiaomiError("no answer")

    def test_lamp_is_not_moved_without_consent_or_way_back(self):
        p = self.make()
        with self.assertRaises(hotspot.NeedsConsent):
            p.switch(True, lambda: self.INFO, self.move)
        p = self.make(key=None)
        with self.assertRaises(hotspot.NeedsPassword):
            p.switch(True, lambda: self.INFO, self.move, True)
        self.assertEqual((self.moves, self.windows.on), ([], False))

    def test_there_and_back(self):
        p = self.make()
        self.assertEqual(p.switch(True, lambda: self.INFO, self.move, True), {"joined": True})
        self.assertGreaterEqual(len(self.windows.key), 20)
        self.assertNotIn(b"homepass1", (self.folder / "n.bin").read_bytes())
        self.assertNotIn(self.windows.key, json.dumps(p.state()))
        p.switch(False, lambda: self.INFO, self.move)
        self.assertEqual(self.moves[-1], ("Home", "homepass1"))

    def test_real_wifi_is_never_copied_while_it_is_there(self):
        p = self.make()
        with self.assertRaises(xiaomi.XiaomiError):
            p.switch(True, self.silent, self.move)
        self.assertFalse(self.windows.on)
        self.seen.clear()
        p.switch(True, self.silent, self.move)
        self.assertEqual((self.windows.name, self.windows.key), ("Home", "homepass1"))
        self.seen.append("Home")
        p.looked = -1e9
        p.tick()
        self.assertFalse(self.windows.on)

    def test_automatic_is_off_until_chosen_and_never_guesses(self):
        p = self.make(seen=())
        self.assertFalse(p.auto)

        def pass_time():
            p.lost, p.looked = time.monotonic() - 100, -1e9
            p.tick()
        for _ in range(3):
            pass_time()
        self.assertFalse(self.windows.on)
        p.automatic(True)
        p.scan = mock.Mock(side_effect=wifi.WifiError)
        for _ in range(3):
            with self.assertRaises(wifi.WifiError):
                pass_time()
        self.assertFalse(self.windows.on)

    def test_users_own_hotspot_is_left_alone(self):
        p = self.make()
        self.windows.start("Mine", "x")
        with mock.patch.object(hotspot.time, "sleep"), self.assertRaises(xiaomi.XiaomiError):
            p.switch(True, lambda: self.INFO, self.move, True)
        self.assertEqual((self.windows.on, self.windows.name, self.moves), (True, "Mine", []))


class Page(unittest.TestCase):
    def test_nothing_from_outside(self):
        page = (Path(lamp.__file__).parent / "ui.html").read_text(encoding="utf-8")
        policy = page.split('http-equiv="Content-Security-Policy"')[1].split(">")[0]
        self.assertIn("default-src 'none'", policy)
        script = policy.split("script-src")[1].split(";")[0]
        self.assertNotIn("unsafe-inline", script)
        # pywebview hands results to the page with eval, so the policy has to allow it. The page itself must not use it.
        code = page.split("<script nonce")[-1]
        self.assertNotRegex(code, r"\beval\(|new Function|document\.write|set(Timeout|Interval)\(\s*[\"'`]")
        for word in ("http://", "https://"):
            self.assertEqual([x for x in page.split(word)[1:] if not x.startswith("www.w3.org/")], [], word)


if __name__ == "__main__":
    unittest.main()
