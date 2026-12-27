"""No Wi-Fi mode: a small 2.4 GHz network made by this PC, for the lamp to join where there is no router.

There are two ways onto it. While the lamp can be reached, it is moved to a network of its own, and moved back later.
Where its Wi-Fi is gone it can't be told anything, so this PC stands in: it makes a network with the same name and
password, which the lamp joins as if nothing had changed. That ends as soon as the real Wi-Fi is seen again.

Windows' temporary hotspot is used, so the name and password saved for the user's own Mobile hotspot stay as they are.
The network lives only as long as this program.
"""
import re
import secrets
import socket
import threading
import time
from pathlib import Path

import vault
from xiaomi import XiaomiError

FILE = Path.home() / ".desk-lamp" / "network.bin"
LETTERS = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def plain(mac):
    return re.sub(r"[^0-9A-F]", "", str(mac or "").upper())


def inside(ip):
    """Is this address on a network that this PC itself runs? Then the PC is its first machine, the router."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((ip, 9))      # only looks up the route; sends nothing
            return s.getsockname()[0] == ip.rpartition(".")[0] + ".1"
    except OSError:
        return False


class Windows:
    """The few things needed from Windows. Every call looks again, because connections come and go."""

    @staticmethod
    def _type(name, space="Windows.Networking.NetworkOperators"):
        import clr  # noqa: F401  (loads .NET, which the window uses too)
        from System import Type
        found = Type.GetType(f"{space}.{name}, {space}, ContentType=WindowsRuntime")
        if found is None:
            raise XiaomiError("This version of Windows can't make a temporary network. Windows 11 is needed.")
        return found

    @staticmethod
    def _wait(job, seconds=25):
        end = time.monotonic() + seconds
        while str(job.Status) == "Started":
            if time.monotonic() > end:
                raise XiaomiError("Windows took too long to change the network.")
            time.sleep(.1)
        return job.GetResults()

    def _manager(self):
        info, tether = self._type("NetworkInformation", "Windows.Networking.Connectivity"), self._type("NetworkOperatorTetheringManager")
        from System.Collections import IEnumerable
        # Any connection Windows remembers will do, even one that is out of range now.
        links = [info.GetMethod("GetInternetConnectionProfile").Invoke(None, None)]
        links += list(IEnumerable(info.GetMethod("GetConnectionProfiles").Invoke(None, None)))
        for link in links:
            if link is None:
                continue
            kind = [link.GetType()]
            if str(tether.GetMethod("GetTetheringCapabilityFromConnectionProfile", kind).Invoke(None, [link])) == "Enabled":
                return tether.GetMethod("CreateFromConnectionProfile", kind).Invoke(None, [link])
        raise XiaomiError("Windows can't make a network on this PC right now. Check that Wi-Fi is turned on.")

    def state(self):
        """(is a hotspot on, its name)"""
        m, end = self._manager(), time.monotonic() + 8
        while str(m.TetheringOperationalState) == "InTransition" and time.monotonic() < end:
            time.sleep(.3)
        on = str(m.TetheringOperationalState) != "Off"
        return on, m.GetCurrentAccessPointConfiguration().Ssid if on else ""

    def start(self, name, password):
        m, kind = self._manager(), self._type("NetworkOperatorTetheringSessionAccessPointConfiguration")
        from System import Activator, Enum
        c = Activator.CreateInstance(kind)
        c.Ssid, c.Passphrase = name, password
        c.Band = Enum.Parse(self._type("TetheringWiFiBand"), "TwoPointFourGigahertz")
        c.AuthenticationKind = Enum.Parse(self._type("TetheringWiFiAuthenticationKind"), "Wpa2")      # all the lamp knows
        if not c.IsBandSupported(c.Band):
            raise XiaomiError("This PC's Wi-Fi can't make a 2.4 GHz network, the only kind the lamp uses.")
        result = self._wait(m.StartTetheringAsync(c))
        if str(result.Status) != "Success":
            raise XiaomiError(f"Windows couldn't start the network ({result.Status}). Check that Wi-Fi is turned on.")

    def stop(self):
        self._wait(self._manager().StopTetheringAsync())

    def clients(self):
        """{MAC address: IP address} of everything on the network."""
        found = {}
        for c in self._manager().GetTetheringClients():
            names = [str(h.CanonicalName) for h in c.HostNames]
            found[plain(c.MacAddress)] = next((n for n in names if re.fullmatch(r"\d+(\.\d+){3}", n)), "")
        return found


class NeedsPassword(XiaomiError):
    """Windows doesn't know the password of the lamp's Wi-Fi, so the user has to give it, once."""


class NeedsConsent(XiaomiError):
    """The lamp would be moved for the first time."""


class Private:
    """`there`: the lamp belongs on this PC's network, because it was moved to it or this PC stands in for its Wi-Fi.
    `on`: the network should be running."""

    LOOK, LOST, GIVE_UP, REST = 25, 20, 180, 900      # seconds: between scans, silent before acting, for joining, before retrying

    def __init__(self, windows=None, file=None, saved_key=lambda ssid: None, scan=lambda: [], changed=lambda: None):
        self.windows, self.file = windows or Windows(), file or FILE
        self.saved_key, self.scan, self.changed = saved_key, scan, changed
        self.lock, self.nudge, self.busy = threading.RLock(), threading.Event(), threading.Lock()
        self.stage, self.error, self.leaving, self.settled, self.closed = "", "", 0, 0, False
        self.twin, self.began, self.looked, self.lost, self.missed, self.rest = False, 0, 0, 0, 0, 0
        self.saved = {}
        try:
            data = vault.load(self.file)
            if all(isinstance(data.get(k, ""), str) for k in ("name", "password", "mac", "home", "key")):
                self.saved = data
        except (OSError, ValueError, KeyError, TypeError):
            pass         # never used, or made by another Windows user

    @property
    def moved(self):
        return bool(self.saved.get("there"))

    @property
    def there(self):
        return self.twin or self.moved

    @property
    def on(self):
        return self.twin or bool(self.saved.get("on"))

    @property
    def auto(self):
        return bool(self.saved.get("auto"))

    def _save(self, **values):
        with self.lock:
            saved = {**self.saved, **values}
            if saved == self.saved:
                return
            vault.save(self.file, saved)
            self.saved = saved

    # ---- the lamp's own Wi-Fi ----
    def note(self, info):
        """Remember which Wi-Fi the lamp is on, for when it can no longer be asked."""
        ssid, mac = (info.get("ap") or {}).get("ssid"), plain(info.get("mac"))
        if ssid and len(mac) == 12 and ssid != self.saved.get("name"):
            if ssid != self.saved.get("home"):
                self._save(home=ssid, key="", mac=mac)
            else:
                self._save(mac=mac)

    def home_key(self, typed=""):
        """The password of the lamp's Wi-Fi: what the user typed, else what Windows has. "" means an open network."""
        if typed:
            if not 8 <= len(typed) <= 63:
                raise XiaomiError("A Wi-Fi password has 8 to 63 characters.")
            self._save(key=typed)
            return typed
        if self.saved.get("key"):
            return self.saved["key"]
        key = self.saved_key(self.saved["home"])
        if key is None:
            raise NeedsPassword(f"Windows doesn't have the password for {self.saved['home']}. Enter it once.")
        return key

    def visible(self):
        """Is the lamp's own Wi-Fi in the air here? Raises if this PC can't tell."""
        return any(p["ssid"] == self.saved.get("home") for p in self.scan())

    def heard(self, ok):
        """Told after every try to reach the lamp, by any route."""
        if ok:
            self.lost = self.missed = self.rest = 0
            if not self.on:
                self.error = ""
        elif not self.lost:
            self.lost = time.monotonic()

    # ---- the network ----
    def lamp_ip(self):
        """Where the lamp is on this network, or "" if it isn't."""
        try:
            return self.windows.clients().get(self.saved.get("mac"), "") if self.on else ""
        except Exception:
            return ""

    def joined(self):
        try:
            return self.on and self.saved.get("mac") in self.windows.clients()
        except Exception:
            return False

    def why(self):
        """Why the lamp can't be reached, in terms of this network."""
        if not self.on:
            return "No Wi-Fi mode is off. Turn it on in settings to reach the lamp."
        if self.leaving:
            return f"The lamp is going back to {self.saved['home']}."
        return self.error or "Waiting for the lamp to join this PC's network."

    def state(self):
        return {"there": self.there, "on": self.on, "twin": self.twin, "auto": self.auto, "stage": self.stage, "error": self.error,
                "joined": self.there and self.joined(), "home": self.saved.get("home", ""), "leaving": bool(self.leaving)}

    def _wanted(self):
        return (self.saved["home"], self.home_key()) if self.twin else (self.saved.get("name"), self.saved.get("password"))

    def _look(self):
        """Is a hotspot on, and is it ours? While starting, Windows can still give the user's own name, so ask twice."""
        mine = self.saved.get("home") if self.twin else self.saved.get("name")
        for wait in (1.5, 0):
            on, name = self.windows.state()
            if not on or name == mine:
                break
            time.sleep(wait)
        return on, on and name == mine

    def _ensure(self):
        """Have the network running. The user's own hotspot is never replaced or stopped."""
        with self.lock:
            on, ours = self._look()
            if ours:
                return
            if on:
                raise XiaomiError("Your Mobile hotspot is on. Turn it off in Windows first, because only one can run at a time.")
            self.windows.start(*self._wanted())

    def _stop(self):
        with self.lock:
            if self._look()[1]:
                self.windows.stop()

    # ---- standing in for the lamp's Wi-Fi ----
    def _stand_in(self, typed=""):
        """Only ever called after a scan showed that the real Wi-Fi isn't here."""
        if not self.home_key(typed):
            raise XiaomiError("The lamp's Wi-Fi has no password. Windows can't make a network like that.")
        with self.lock:
            self.twin = True
            try:
                self._ensure()
            except BaseException:
                self.twin = False
                raise
        self.error, self.began, self.looked = "", time.monotonic(), time.monotonic()
        self.nudge.set()
        self.changed()

    def _step_back(self):
        with self.lock:
            self._stop()
            self.twin, self.error, self.lost, self.missed = False, "", 0, 0
        self.changed()

    # ---- the switch ----
    def switch(self, on, info, move, sure=False, typed=""):
        """Turn No Wi-Fi mode on or off, choosing the way that works here."""
        if not self.busy.acquire(timeout=15):      # a scan may be running
            raise XiaomiError("Still working on the last change.")
        try:
            self.stage = "looking"
            return self._on(info, move, sure, typed) if on else self._off(move, typed)
        finally:
            self.stage = ""
            self.busy.release()
            self.nudge.set()

    def _on(self, info, move, sure, typed):
        self.rest = 0
        if self.on:
            return {}
        if self.moved:                    # it was moved earlier and is waiting for this network
            self._ensure()
            self.error, self.leaving = "", 0
            self._save(on=True)
            self.changed()
            return {}
        try:
            found = info()
        except XiaomiError:
            found = None
        if found:
            self.note(found)
            self.home_key(typed)          # be sure of the way back before the lamp goes anywhere
            if not (sure or self.saved.get("tried")):
                raise NeedsConsent("ask first")
            return {"joined": self._move_here(move)}
        if not self.saved.get("home"):
            raise XiaomiError("Open the app once on the lamp's own Wi-Fi first, so it can note which one that is.")
        if self.visible():
            raise XiaomiError(f"The lamp isn't answering, but its Wi-Fi, {self.saved['home']}, is here. Check that the lamp is plugged in.")
        self._stand_in(typed)
        return {}

    def _off(self, move, typed):
        if self.twin:
            self.rest = time.monotonic() + self.REST      # Automatic doesn't undo what the user just did
            self._step_back()
            return {}
        if not self.moved:
            return {}
        if not self.joined():             # the lamp can't be told to go back now, so it waits for this network
            self._save(on=False)
            self._stop()
            self.changed()
            return {}
        key = self.home_key(typed)
        if not self.visible():
            raise XiaomiError(f"{self.saved['home']} isn't in range, so the lamp stays with this PC. Turn this off when you're back there.")
        self.stage = "returning"
        move(self.saved["home"], key)
        self.leave()
        return {}

    def _move_here(self, move, wait=75):
        """Make the network, then send the lamp to it. Nothing changes for the lamp unless the network is up."""
        self.stage, moved = "network", False
        try:
            if len(self.saved.get("mac", "")) != 12 or not self.saved.get("home"):
                raise XiaomiError("The lamp didn't say which device it is. Try again.")
            # The same name and password are used every time, and saved first, so the lamp can always be let back in.
            keep = {} if self.saved.get("name") else {"name": "DeskLamp-" + "".join(secrets.choice(LETTERS) for _ in range(4)),
                                                      "password": "".join(secrets.choice(LETTERS) for _ in range(20))}
            self._save(**keep, there=False, on=False)
            self._ensure()
            self.stage = "moving"
            move(self.saved["name"], self.saved["password"])
            moved, self.settled = True, time.monotonic() + wait + 30
            self._save(there=True, on=True)
            self.error, self.leaving, self.stage = "", 0, "joining"
            self.changed()
            end = time.monotonic() + wait
            while time.monotonic() < end:
                if self.lamp_ip():
                    self._save(tried=True)
                    return True
                time.sleep(1)
            return False
        finally:
            if not moved:
                try:
                    self._stop()
                except Exception:
                    pass

    def automatic(self, on, typed=""):
        if on:
            if not self.saved.get("home"):
                raise XiaomiError("Open the app once on the lamp's own Wi-Fi first, so it can note which one that is.")
            if not self.home_key(typed):
                raise XiaomiError("The lamp's Wi-Fi has no password. Windows can't make a network like that.")
        self.rest = 0
        self._save(auto=bool(on))
        self.nudge.set()

    def leave(self):
        """The lamp was sent to another network. This one stays up briefly, in case it comes back."""
        if self.moved:
            self.leaving = time.monotonic() + 45
            self.nudge.set()

    def gone(self, ip):
        """The lamp answered directly at `ip`. If that isn't on this network, it is on another one after all."""
        if not self.there or self.stage or time.monotonic() < self.settled or inside(ip) or self.joined():
            return
        if self.twin:
            self._step_back()
        else:
            self._save(there=False, on=False)
            self._stop()
            self.leaving = 0
            self.changed()

    # ---- keeping it going ----
    def tick(self):
        """Keep the network up: Windows drops it after sleep, and when nothing is connected for a while."""
        if self.busy.acquire(blocking=False):
            try:
                self._tend(time.monotonic())
            finally:
                self.busy.release()

    def _tend(self, now):
        if self.twin and self._twin_done(now):
            return self._step_back()
        if not self.on:
            if self.auto and not self.moved and self._home_is_gone(now):
                try:
                    self._stand_in()
                except XiaomiError as e:
                    self.error, self.missed = str(e), 0
            return
        if self.leaving and now > self.leaving:
            here = self.saved["mac"] in self.windows.clients()      # if Windows can't say, ask again later
            self.leaving = 0
            if not here:
                self._save(there=False, on=False)
                self._stop()
                return self.changed()
        try:
            self._ensure()
            self.error = ""
        except Exception as e:
            self.error = str(e) if isinstance(e, XiaomiError) else f"Windows couldn't start the network ({type(e).__name__})."

    def _twin_done(self, now):
        """Two networks with one name would confuse every device around, so give way to the real one at once."""
        if now - self.looked < self.LOOK:
            return False
        self.looked = now
        try:
            if self.visible():
                return True
        except Exception:
            pass          # can't tell: ask again next time
        if self.joined():
            self.began = now
        elif self.auto and now - self.began > self.GIVE_UP:        # the lamp isn't here either
            self.rest = now + self.REST
            return True
        return False

    def _home_is_gone(self, now):
        """The lamp has been silent for a while, and two scans in a row don't show its Wi-Fi."""
        if not self.lost or now - self.lost < self.LOST or now < self.rest or now - self.looked < self.LOOK / 2:
            return False
        self.looked = now
        self.missed = 0 if self.visible() else self.missed + 1      # an error means it can't tell, so nothing happens
        return self.missed >= 2 and bool(self.lost)

    def watch(self):
        while not self.closed:
            try:
                self.tick()
            except Exception:
                self.missed = 0          # never let one bad check end the watching
            self.nudge.wait((20 if self.error else 5) if self.on or self.auto else None)
            self.nudge.clear()

    def close(self):
        self.closed = True
        self.nudge.set()
        if self.on:
            self._stop()
