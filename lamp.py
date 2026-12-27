"""Control a Mi LED Desk Lamp 1S (MJTD01SYL) from this PC over Wi-Fi, using HomeKit.

lamp.py                  open the control window
lamp.py pair             pair with the lamp (asks for the 8-digit HomeKit code)
lamp.py on | off | toggle | status
lamp.py brightness 60    1-100 %
lamp.py temp 4000        colour temperature in kelvin
lamp.py unpair           remove this PC from the lamp
"""
import asyncio
import json
import re
import sys
import threading
import time
import types
from pathlib import Path


def _plain_json():
    """Stand in for orjson, which aiohomekit uses: every release has unfixed memory-safety flaws (CVE-2026-111182,
    -111186, -111189, -120506). Python's own json does the same job here."""
    m = types.ModuleType("orjson")
    m.JSONDecodeError, m.OPT_NON_STR_KEYS, m.OPT_INDENT_2, m.OPT_APPEND_NEWLINE = json.JSONDecodeError, 0, 1, 0
    m.loads = lambda s: json.loads(s if isinstance(s, str) else bytes(s))
    m.dumps = lambda data, default=None, option=0: json.dumps(
        data, default=default, ensure_ascii=False, indent=2 if option & 1 else None, separators=None if option & 1 else (",", ":")).encode()
    sys.modules["orjson"] = m


_plain_json()

from aiohomekit.characteristic_cache import CharacteristicCacheMemory
from aiohomekit.controller.ip.controller import IpController
from aiohomekit.controller.ip.discovery import IpDiscovery
from aiohomekit.exceptions import AuthenticationError, HomeKitException
from aiohomekit.zeroconf import HAP_TYPE_TCP, HomeKitService
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

import vault

LAMP_MODEL = "MJTD01SYL"
APP_DIR = Path(__file__).resolve().parent  # inside DeskLamp.exe this is its temporary unpack folder
PAIRING_FILE = Path.home() / ".desk-lamp" / "pairing.json"  # shared by the script and the exe
BASE = "-0000-1000-8000-0026BB765291"
TYPES = {"00000025" + BASE: "on", "00000008" + BASE: "brightness", "000000CE" + BASE: "mired"}


class LampError(Exception):
    pass


async def find_lamps(timeout=8, want=None):
    """List desk lamps on the network. With want (a HomeKit id), stop as soon as that lamp answers."""
    # unicast=True asks for direct replies, which Windows Firewall lets through on Public networks.
    azc = AsyncZeroconf(unicast=True)
    names, found = asyncio.Queue(), {}

    def changed(zeroconf, service_type, name, state_change):
        names.put_nowait(name)

    async def collect():
        while True:
            name = await names.get()
            info = AsyncServiceInfo(HAP_TYPE_TCP, name)
            try:
                if not await info.async_request(azc.zeroconf, 1500):
                    continue
                service = HomeKitService.from_service_info(info)
            except ValueError:
                continue  # some other HomeKit device with an incomplete record
            if service.model == LAMP_MODEL:
                found[service.id.lower()] = service
                if want and service.id.lower() == want.lower():
                    return

    browser = AsyncServiceBrowser(azc.zeroconf, HAP_TYPE_TCP, handlers=[changed])
    try:
        await asyncio.wait_for(collect(), timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        await browser.async_cancel()
        await azc.async_close()
    return list(found.values())


async def discover(lamp_id):
    """Find one lamp by its HomeKit id, so a changed IP address does not matter."""
    for service in await find_lamps(want=lamp_id):
        if service.id.lower() == lamp_id.lower():
            return service
    raise LampError("Lamp not found on this Wi-Fi. Is it plugged in?")


def is_free(service):
    return bool(int(service.status_flags) & 1)


def clean_modes(modes):
    """Keep only well-formed modes, within what the lamp can do."""
    kept = {}
    for m in modes if isinstance(modes, list) else []:
        try:
            name = " ".join("".join(c for c in m["name"] if c.isprintable()).split())[:20]
            if name and re.fullmatch(r"my-[0-9a-z]{1,16}", m["id"]):
                kept[m["id"]] = {"id": m["id"], "name": name, "brightness": max(1, min(100, round(m["brightness"]))),
                                 "kelvin": max(2600, min(5000, round(m["kelvin"])))}
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    return list(kept.values())[:40]


class Lamp:
    def __init__(self, path=PAIRING_FILE):
        self.path = Path(path)
        self.pairing = None
        self.chars = {}
        self.on_change = None  # called with e.g. {'brightness': 40} when the lamp reports a change
        self.hint = None       # called for the lamp's address when something else already knows it
        self.lock = asyncio.Lock()

    @property
    def paired(self):
        return self.path.exists()

    def _save(self, data):
        vault.save(self.path, data)

    def codes(self):
        """Codes that have worked before, by lamp id, so they never need typing twice."""
        try:
            saved = vault.load(self.path.with_name("codes.json"))
            return {k: v for k, v in saved.items() if isinstance(v, str) and re.fullmatch(r"\d{8}", v)}
        except (OSError, ValueError):
            return {}

    def modes(self):
        """The light settings the user saved under their own names."""
        try:
            return clean_modes(json.loads(self.path.with_name("modes.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return []

    def save_modes(self, modes):
        modes, file = clean_modes(modes), self.path.with_name("modes.json")
        file.parent.mkdir(parents=True, exist_ok=True)
        part = file.with_suffix(".part")          # written whole or not at all
        part.write_text(json.dumps(modes, ensure_ascii=False, indent=1), encoding="utf-8")
        part.replace(file)
        return modes

    def _load(self):
        try:
            data = vault.load(self.path)
            data["AccessoryPairingID"], data["AccessoryIP"]
            return data
        except (OSError, ValueError, KeyError):
            raise LampError(f"The saved pairing is damaged, or was made by another Windows user: {self.path}") from None

    async def pair(self, code, lamp_id=None):
        digits = re.sub(r"\D", "", code)
        if len(digits) != 8:
            raise LampError("The HomeKit code has 8 digits, like 123-45-678.")
        if self.paired:
            raise LampError("This PC is already paired with the lamp.")
        # Prove the keys can be saved before the lamp commits to them.
        probe = self.path.with_name("probe.bin")
        vault.save(probe, {"probe": 1})
        probe.unlink()
        if not lamp_id:
            free = [s for s in await find_lamps(3) if is_free(s)]
            if len(free) != 1:
                raise LampError(f"Found {len(free)} lamps ready to pair. Open the window to choose one."
                                if free else "No lamp ready to pair was found on this network.")
            lamp_id = free[0].id
        service = await discover(lamp_id)
        if not is_free(service):
            raise LampError("This lamp is already paired with another PC or phone. Unpair it there first.")
        discovery = IpDiscovery(self._controller(), service)
        try:
            finish = await discovery.async_start_pairing("lamp")
            pairing = await finish(f"{digits[:3]}-{digits[3:5]}-{digits[5:]}")
        except AuthenticationError:
            raise LampError("The lamp rejected that code. Check the 8 digits and try again.") from None
        finally:
            await discovery.close()
        self._save(dict(pairing.pairing_data))
        await pairing.close()
        try:
            vault.save(self.path.with_name("codes.json"), {**self.codes(), service.id.lower(): digits})
        except OSError:
            pass  # pairing worked; only the convenience of remembering the code is lost

    @staticmethod
    def _controller():
        return IpController(CharacteristicCacheMemory(), None)

    async def _connect(self, data=None):
        if self.pairing:
            return
        if not self.paired:
            raise LampError("Not paired yet.")
        pairing = self._controller().load_pairing("lamp", data or self._load())
        try:
            accessories = await pairing.list_accessories_and_characteristics()
        except BaseException:
            await pairing.close()
            raise
        chars = {}
        for acc in accessories:
            for service in acc["services"]:
                found = {TYPES[c["type"].upper()]: (acc["aid"], c)
                         for c in service["characteristics"] if c["type"].upper() in TYPES}
                if "brightness" in found:
                    chars = found
        if "on" not in chars:
            await pairing.close()
            raise LampError("The lamp did not list any light controls.")
        self.pairing, self.chars = pairing, chars
        if self.on_change:
            ids = {(aid, c["iid"]): key for key, (aid, c) in chars.items()}

            def changed(event):
                state = {ids[k]: v["value"] for k, v in event.items() if k in ids and "value" in v}
                if "on" in state:
                    state["on"] = bool(state["on"])
                if state:
                    self.on_change(state)
            pairing.dispatcher_connect(changed)
            await pairing.subscribe(set(ids))

    async def close(self):
        pairing, self.pairing = self.pairing, None
        if pairing:
            await pairing.close()

    async def _hinted(self):
        """The saved pairing at the address in the hint, if that is news."""
        ip = await asyncio.to_thread(self.hint) if self.hint and self.paired and not self.pairing else ""
        data = self._load() if ip else {}
        return {**data, "AccessoryIP": ip, "AccessoryIPs": [ip]} if ip and data["AccessoryIP"] != ip else None

    async def _run(self, action):
        async with self.lock:
            try:
                hinted = await self._hinted()
                await self._connect(hinted)
                if hinted:
                    self._save(hinted)
                return await action()
            except (HomeKitException, OSError, asyncio.TimeoutError):
                # Dropped connection, new IP address, or something else answering at the old one: look again, retry once.
                await self.close()
                data = self._load()
                service = await discover(data["AccessoryPairingID"])
                data.update(AccessoryIP=service.address, AccessoryIPs=service.addresses,
                            AccessoryPort=service.port)
                # Anyone on the network can claim the lamp's id. Only the real lamp passes the key check in _connect,
                # so an address is not saved before that.
                await self._connect(data)
                self._save(data)
                return await action()

    def limits(self, key, low, high):
        c = self.chars[key][1] if key in self.chars else {}
        # The lamp advertises 50-400 mired but its LEDs only cover about 2600-5000 K, so keep the tighter range.
        return max(low, c.get("minValue", low)), min(high, c.get("maxValue", high))

    async def status(self):
        async def action():
            ids = {(aid, c["iid"]): key for key, (aid, c) in self.chars.items()}
            result = await self.pairing.get_characteristics(set(ids))
            state = {ids[k]: v["value"] for k, v in result.items() if k in ids and "value" in v}
            if "on" not in state:
                raise LampError("The lamp did not report its state.")
            state["on"] = bool(state["on"])
            return state
        return await self._run(action)

    async def set(self, **values):
        async def action():
            writes = []
            for key, value in values.items():
                if key not in self.chars:
                    raise LampError(f"This lamp does not offer '{key}'.")
                if key != "on":
                    low, high = self.limits(key, 1 if key == "brightness" else 200,
                                            100 if key == "brightness" else 385)
                    value = max(low, min(high, round(value)))
                aid, c = self.chars[key]
                writes.append((aid, c["iid"], value))
            errors = [r["description"] for r in (await self.pairing.put_characteristics(writes)).values()
                      if r["status"] != 0]
            if errors:
                raise LampError(f"The lamp refused the change: {errors[0]}")
        await self._run(action)

    async def unpair(self):
        async def action():
            await self.pairing.remove_pairing(self.pairing.pairing_data["iOSPairingId"])
        await self._run(action)
        await self.close()
        self.path.unlink()


def describe(state):
    text = "on" if state["on"] else "off"
    if "brightness" in state:
        text += f", brightness {state['brightness']}%"
    if state.get("mired"):
        text += f", {round(1_000_000 / state['mired'])} K"
    return text


async def cli(args, lamp=None):
    lamp = lamp or Lamp()
    command, value = args[0].lower(), args[1] if len(args) > 1 else None
    try:
        if command == "pair":
            await lamp.pair(input("8-digit HomeKit code from the lamp: "))
            print("Paired.")
        elif command == "unpair":
            await lamp.unpair()
            print("Unpaired.")
            return
        elif command in ("on", "off"):
            await lamp.set(on=command == "on")
        elif command == "toggle":
            await lamp.set(on=not (await lamp.status())["on"])
        elif command == "brightness" and value:
            await lamp.set(on=True, brightness=float(value.rstrip("%")))
        elif command == "temp" and value and float(value.lower().rstrip("k")) > 0:
            await lamp.set(on=True, mired=1_000_000 / float(value.lower().rstrip("k")))
        elif command != "status":
            raise LampError(__doc__)
        print("Lamp is", describe(await lamp.status()))
    finally:
        await lamp.close()


def gui():
    import base64
    import ctypes
    import queue
    import secrets
    import webbrowser

    import webview

    import hotspot
    import wifi
    import xiaomi

    # Without Microsoft's WebView2 the window would quietly use Internet Explorer's engine, which ignores the page's
    # content security policy. Better no window than an unprotected one.
    from webview.platforms import winforms
    if not winforms.is_chromium:
        ctypes.WinDLL("user32", winmode=0x800).MessageBoxW(None, "Desk Lamp needs Microsoft Edge WebView2 Runtime, a free "
                                                           "Windows component.\n\nInstall it from Microsoft, then open Desk Lamp again.", "Desk Lamp", 0x40)
        return

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    lamp, changes = Lamp(), queue.Queue()
    for file in (lamp.path, lamp.path.with_name("codes.json"), xiaomi.KEY_FILE):
        vault.upgrade(file)
    lamp.on_change = changes.put
    extras = xiaomi.Extras(lambda: vault.load(lamp.path)["AccessoryIP"])
    cloud, jobs = xiaomi.Cloud(), set()

    def switched(away):
        """Joined or left the lamp's network. Requests still waiting on the old path are dropped and asked again."""
        if away:
            for job in list(jobs):
                job.cancel()
            asyncio.run_coroutine_threadsafe(lamp.close(), loop)
        changes.put({"moved": away})

    route = xiaomi.Route(cloud, extras.address, switched, lambda: look())
    extras.cloud, extras.away = cloud, route.is_away

    def replaced():
        """The lamp changed networks: the old connection is dead, but doesn't know it."""
        asyncio.run_coroutine_threadsafe(lamp.close(), loop)
        route.nudge.set()
        if private.there and route.choice == "cloud":
            route.choice = "auto"
        if route.choice != "cloud":
            changes.put({"moved": False})

    private = hotspot.Private(saved_key=wifi.saved_key, scan=wifi.access_points, changed=replaced)
    noted = threading.Event()
    route.private, lamp.hint = lambda: private.there, lambda: private.there and private.lamp_ip()

    def look():
        """Search this network for the lamp under a new address. Finding it saves the address."""
        try:
            asyncio.run_coroutine_threadsafe(lamp.status(), loop).result(40)
            route.nudge.set()
        except Exception:
            pass

    def extra(action, *args):
        try:
            return action(*args) or {}
        except xiaomi.XiaomiError as e:
            return {"error": str(e)}
        except Exception as e:
            return {"error": f"That didn't work ({type(e).__name__}). Try again."}

    def call(coro):
        """Run on the lamp's event loop and hand the page a result or a readable error."""
        job = asyncio.run_coroutine_threadsafe(coro, loop)
        jobs.add(job)
        try:
            return job.result(40) or {}
        except LampError as e:
            return {"error": str(e)}
        except Exception as e:
            job.cancel()  # a stuck request must not hold up the ones after it
            return {"error": f"Can't reach the lamp ({type(e).__name__}). Trying again."}
        finally:
            jobs.discard(job)

    def either(direct, remote):
        """Do it directly, or through the servers while this PC is on another network."""
        if not route.is_away():
            result = call(direct())
            if "error" not in result or not route.is_away():
                if private.there:
                    if "error" in result:
                        result["error"] = result["error"] if private.joined() else private.why()
                    else:
                        extra(private.gone, extras.address())
                elif extras.ready and not cloud.ready and result.get("error", "").startswith("Lamp not found"):
                    result["error"] = "Lamp not found on this Wi-Fi. If you're elsewhere, turn on Control from anywhere in settings."
                return result
        return extra(remote)

    def ask_lamp():
        """The lamp's own report, straight from the lamp."""
        if route.is_away():
            raise xiaomi.XiaomiError("away")
        return extras.send("miIO.info")

    def glance():
        """Mode and timer come over Xiaomi's protocol, which can be silent while the lamp itself works fine."""
        if route.is_away():
            raise xiaomi.XiaomiError("away")
        seen = extras.glance()
        if not noted.is_set() and not private.there:
            try:
                private.note(ask_lamp())
                noted.set()
            except Exception:
                pass
        return {"aside": seen}

    aside = xiaomi.Aside(glance, changes.put)

    def switching(action, *args):
        """What stops a switch can be a question for the user instead of an error."""
        def run():
            try:
                return action(*args)
            except hotspot.NeedsPassword:
                return {"password": private.saved["home"]}
            except hotspot.NeedsConsent:
                return {"consent": True}
        return extra(run)

    class Api:
        def status(self):
            polled[0] = time.monotonic()
            if not lamp.paired:
                return {"unpaired": True}
            state = either(lamp.status, lambda: {**extras.status(), "via": "cloud"})
            private.heard("error" not in state)
            if private.there and "error" not in state and "via" not in state:
                state["private"] = True
            if extras.ready and "error" not in state and "via" not in state:
                aside.start()
            return state

        def set(self, values):
            aside.outdated()
            if values.pop("stop", False):
                extra(extras.stop)
            direct = {("mired" if k == "kelvin" else k): 1_000_000 / v if k == "kelvin" else v for k, v in values.items()}
            return either(lambda: lamp.set(**direct), lambda: extras.set(**values))

        def scan(self):
            async def scan():
                return {"lamps": [{"id": s.id, "name": s.name.rpartition("-")[2], "free": is_free(s),
                                   "code": lamp.codes().get(s.id.lower(), "")}
                                  for s in await find_lamps(2.5)]}
            return call(scan())

        def pair(self, code, lamp_id):
            return call(lamp.pair(code, lamp_id))

        def modes(self):
            return {"modes": lamp.modes()}

        def save_modes(self, modes):
            try:
                return {"modes": lamp.save_modes(modes)}
            except OSError as e:
                return {"error": f"Couldn't save your modes ({e.strerror or type(e).__name__})."}

        # ---- advanced features, over Xiaomi's local protocol ----
        def details(self):
            own = private.state()
            state = extra(extras.details) if extras.ready else {"signin": True}
            if "error" in state and own["there"] and not own["joined"] and not route.is_away():
                state["error"] = private.why()
            return {**state, "anywhere": cloud.ready, "away": route.is_away(), "choice": route.choice, "own": own}

        def own_state(self):
            return private.state()

        def own_switch(self, on, sure=False, password=""):
            """No Wi-Fi mode on or off. May answer {"consent"} or {"password"}: ask the user, then call again."""
            return switching(private.switch, on is True, ask_lamp, extras.move, sure is True, str(password))

        def own_auto(self, on, password=""):
            return switching(private.automatic, on is True, str(password))

        def mode(self, name):
            aside.outdated()
            return extra(extras.mode, name)

        def focus(self, work, rest):
            aside.outdated()
            return extra(extras.focus, work, rest)

        def stop(self):
            aside.outdated()
            return extra(extras.stop)

        def timer(self, minutes):
            aside.outdated()
            return extra(extras.timer, minutes)

        def option(self, name, on):
            return extra(extras.option, name, on)

        def knob(self, action):
            return extra(extras.knob, action)

        def save_default(self):
            return extra(extras.save_default)

        def move(self, ssid, password):
            result = extra(extras.move, ssid, password)
            if "error" not in result:
                noted.clear()
                if private.there:
                    private.leave()
                else:
                    cloud.set_homes([])      # this network is no longer the lamp's
            return result

        def networks(self, lamp_ap=""):
            """Scan with this PC. "blind" means it sees nothing on 2.4 GHz, the only band the lamp has."""
            try:
                points = wifi.access_points()
            except wifi.WifiError as e:
                return {"error": str(e)}
            here = next((p["rssi"] for p in points if p["bssid"] == (lamp_ap or "").upper()), None)
            return {"networks": wifi.networks(points), "blind": not any(p["ghz"] == 2.4 for p in points), "here": here}

        def signin_start(self):
            def begin():
                self._session = xiaomi.SignIn()
                image, self._url = self._session.start()
                return {"qr": base64.b64encode(image).decode()}
            return extra(begin)

        def signin_browser(self):
            webbrowser.open(self._url)

        def signin_wait(self):
            return extra(lambda: {} if self._session.wait() else {"expired": True})

        def signin_finish(self, anywhere=False):
            """Fetch the lamp's key. With `anywhere`, also keep the session for use on other networks."""
            def finish():
                session = self._session
                key = session.lamp_key(extras.did())
                xiaomi.save_key(key)
                if anywhere is True:
                    cloud.turn_on(session.account(), key)
                    route.check()
                    route.nudge.set()
                self._session = None
            return extra(finish)

        def connect(self, choice):
            """Overrule how the lamp is reached until the app closes: "auto", "direct" or "cloud"."""
            def switch():
                if choice not in ("auto", "direct", "cloud"):
                    raise ValueError
                if choice == "cloud" and not cloud.ready:
                    return {"signin": True}
                route.choice = choice
                route.check()
                route.nudge.set()
                return {"away": route.away}
            return extra(switch)

        def anywhere_off(self):
            def forget():
                cloud.turn_off()
                if route.choice == "cloud":
                    route.choice = "auto"
                route.check()
            return extra(forget)

        def grow(self, pixels):
            """Make the window taller, keeping it on its screen. A maximized window stays as it is."""
            user = ctypes.WinDLL("user32", winmode=0x800)
            hwnd = ctypes.c_void_p(window.native.Handle.ToInt64())
            if user.IsZoomed(hwnd):
                return
            box, info = (ctypes.c_long * 4)(), (ctypes.c_long * 10)(40)      # RECT; MONITORINFO: size, monitor, work area, flags
            user.MonitorFromWindow.restype = ctypes.c_void_p
            user.GetWindowRect(hwnd, box)
            user.GetMonitorInfoW(ctypes.c_void_p(user.MonitorFromWindow(hwnd, 2)), info)
            left, top, right, bottom = box
            ceiling, floor = info[6], info[8]
            height = max(bottom - top, min(bottom - top + max(0, round(pixels)), floor - ceiling))
            top = max(ceiling, min(top, floor - height))
            user.SetWindowPos(hwnd, None, left, top, right - left, height, 0x14)      # no reordering, no focus change

        def caption(self, colour, dark_text):
            """Tint the Windows title bar (Windows 11; ignored elsewhere)."""
            red, green, blue = bytes.fromhex(colour.lstrip("#"))
            hwnd = ctypes.c_void_p(window.native.Handle.ToInt64())
            for attribute, value in ((35, red | green << 8 | blue << 16), (36, 0 if dark_text else 0xFFFFFF)):
                dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(ctypes.c_int(value)), 4)

    dwm = ctypes.WinDLL("dwmapi", winmode=0x800)  # from System32 only
    # Handing the page over as text avoids a local web server. The one-time nonce lets only our own script run.
    page = (APP_DIR / "ui.html").read_text(encoding="utf-8").replace("__NONCE__", secrets.token_urlsafe(16))
    page = page.replace("__SCENE__", (APP_DIR / "scene.json").read_text(encoding="utf-8"))
    api, polled = Api(), [time.monotonic()]
    window = webview.create_window("Desk Lamp", html=page, js_api=api,
                                   width=440, height=820, min_size=(380, 640), background_color="#0b0d14")

    def keep_asking():
        """The page rests while the window is minimized. Someone still has to notice that the lamp has gone."""
        while True:
            time.sleep(3)
            if time.monotonic() - polled[0] > 9:
                try:
                    api.status()
                except Exception:
                    pass

    def lock_page():
        """The page can control the lamp, so nothing else may ever load in this window."""
        def refuse(sender, args):
            args.Cancel = True
        window.events.loaded -= lock_page
        window.native.browser.webview.NavigationStarting += refuse
        # Not earlier: it uses .NET, and the window must be the one to load that.
        threading.Thread(target=private.watch, daemon=True).start()

    window.events.loaded += lock_page

    def forward():
        while (change := changes.get()) is not None:
            try:
                window.evaluate_js(f"window.lampChanged && lampChanged({json.dumps(change)})")
            except Exception:
                pass  # the window is closing or still loading; the page also refreshes itself

    threading.Thread(target=forward, daemon=True).start()
    threading.Thread(target=route.watch, daemon=True).start()
    threading.Thread(target=keep_asking, daemon=True).start()
    webview.start()
    changes.put(None)
    closing = threading.Thread(target=private.close, daemon=True)      # Windows also ends the network with this program
    closing.start()
    closing.join(5)
    try:
        asyncio.run_coroutine_threadsafe(lamp.close(), loop).result(2)
    except Exception:
        pass


if __name__ == "__main__":
    if len(sys.argv) > 1:
        if getattr(sys, "frozen", False):
            # The exe has no console of its own, so print to the terminal it was started from, if any.
            import ctypes
            if ctypes.windll.kernel32.AttachConsole(-1):
                sys.stdout = sys.stderr = open("CONOUT$", "w", encoding="utf-8")
            if sys.argv[1].lower() == "pair":
                sys.exit("Open DeskLamp.exe without a command to pair.")
        try:
            asyncio.run(cli(sys.argv[1:]))
        except (LampError, ValueError) as e:
            sys.exit(str(e))
        except Exception as e:
            sys.exit(f"Could not control the lamp: {type(e).__name__}: {e}")
    else:
        gui()
