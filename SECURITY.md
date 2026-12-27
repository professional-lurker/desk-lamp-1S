# Security

## Reporting a problem
Please use **Report a vulnerability** on this repository's Security tab, so it stays private until there is a fix.
Leave out your own pairing code, lamp key, Wi-Fi password and sign-in details.

## What the app protects
| Data | Where it is | Protection |
|---|---|---|
| HomeKit pairing keys and code | `%USERPROFILE%\.desk-lamp` | Encrypted by Windows (DPAPI) for your Windows user |
| Lamp's Xiaomi key | same folder | same |
| Xiaomi session, only with Control from anywhere on | same folder | same |
| No Wi-Fi mode's network password | same folder | same |
| Your own modes (names and light levels) | same folder | Plain text |

The app never asks for your Xiaomi password. You sign in on Xiaomi's own page.

- **Network:** it opens no listening control port. Main controls use HomeKit's encrypted, authenticated connection. Sign-in
  only follows HTTPS addresses that belong to Xiaomi.
- **Window:** the page is built in, and a content security policy blocks outside content. Without WebView2 the app refuses to start.
- **Dependencies:** versions and checksums are pinned. `orjson` is replaced because of its known memory-safety flaws.

## What it can't protect against
- A program running as your Windows user can read what the app can read.
- Modes, timers and lamp details use Xiaomi's local protocol. It is encrypted with a key that never changes and is
  weaker than HomeKit.
- **Moving the lamp to another Wi-Fi** sends that Wi-Fi's password over the same local protocol.
- No Wi-Fi mode's **Automatic** option makes this PC use your Wi-Fi's name and password while the real one is out of reach.
  Devices that know that Wi-Fi may join the PC. It is off unless you turn it on.
- The exe isn't code-signed, so check its SHA-256 against the one on the release page.
