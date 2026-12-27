# Desk Lamp

Control a **Mi LED Desk Lamp 1S** from Windows. One file, no phone app, and no account for the main controls.

![A 60-second tour: power, brightness, temperature, modes, timers, knob settings, Wi-Fi, connections and window shapes](docs/demo.webp)

[Watch it in full quality](docs/demo.mp4) · [Download the app](../../releases/latest) · [See every feature](#every-feature)

## What it does
- On and off, brightness (1–100%) and temperature (2,600–5,000 K), over your own Wi-Fi
- One-click modes, including your own
- The window shows the lamp's current light, and works tall, wide or full screen
- With a one-time Xiaomi sign-in: built-in modes, timers, knob actions, lamp details and moving the lamp to another Wi-Fi
- **Control from anywhere** (optional): use the lamp from a different network through Xiaomi's servers
- **No Wi-Fi mode** (experimental): connect the lamp straight to the PC

## Every feature
![Overview of every feature, shown with the app's own controls](docs/overview.png)

The pictures and the film show the real app with sample data.

## What you need
- A lamp marked **MJTD01SYL** on its sticker. Other models are ignored.
- 64-bit Windows 11. The main controls may work on Windows 10, but that is untested.
- [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/), which Windows 11 already has.
- The lamp and PC on the same network, and the 8-digit HomeKit code from the lamp's sticker.

## Start
1. Download `DeskLamp.exe` from **Releases**. It isn't signed, so Windows may warn about an unknown publisher.
   Compare its SHA-256 with `DeskLamp.exe.sha256` on the release page: `Get-FileHash DeskLamp.exe`
2. Open it and type the HomeKit code.

The lamp must not be paired with Apple Home or another PC. To free it from this app, run `DeskLamp.exe unpair`.
If it is paired elsewhere, remove it there or reset the lamp.

## Good to know
- It has been used with one lamp, one PC and one Wi-Fi network. Reports from other setups are welcome.
- One lamp per PC, and one PC per lamp.
- No Wi-Fi mode has been tested with a stand-in lamp only. It needs a Wi-Fi card that can create a 2.4 GHz network.
- Xiaomi features use unofficial methods, so a Xiaomi update could break them. The main controls don't depend on them.
- Your data stays in `%USERPROFILE%\.desk-lamp`. [SECURITY.md](SECURITY.md) says how it is protected.

## Build it yourself
With 64-bit Python 3.12:

```bat
setup.cmd
venv\Scripts\python -m unittest discover tests
build.cmd
```

`lamp.cmd` runs the app without building. `lamp.cmd status`, `on`, `off`, `brightness 60` and `temp 4000` work from a terminal.
The lamp picture comes from the Blender model in `model`; `model\render.cmd` rebuilds it.

| File | Job |
|---|---|
| `lamp.py` | Window, HomeKit control, commands |
| `ui.html` | The page |
| `xiaomi.py` | Xiaomi's local protocol, sign-in, Control from anywhere |
| `hotspot.py`, `wifi.py` | No Wi-Fi mode and nearby networks |
| `vault.py` | Encrypted storage |

## Make a release
1. Set the version in `version.txt` and describe it in `CHANGELOG.md`.
2. Push a tag such as `v1.0.0`. GitHub tests and builds the app, then makes a draft release with the exe, its checksum and the film.
3. Check the draft on the Releases page and publish it.

## Licence
[MIT](LICENSE). Bundled packages keep their own licences: [THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt).

Not made or endorsed by Xiaomi, Yeelight or Apple. Their names are used only to say what the app works with.
