# Changes

## 1.0.1

- Fixed: the app could show "Connecting", lock its controls and miss presses while the lamp was connected. This happened when the lamp's Xiaomi side didn't answer. Power, brightness and temperature no longer wait for it.

## 1.0.0

The first public version, for the Mi LED Desk Lamp 1S (MJTD01SYL) on 64-bit Windows 11.

**What it does**
- Power, brightness and temperature over your own Wi-Fi, with no account
- Seven built-in modes, and any light saved as your own mode
- Timers, focus sessions, knob double-click, starting light and Child mode
- Wi-Fi details, and moving the lamp to another network
- Control from anywhere through Xiaomi's servers, if you turn it on
- No Wi-Fi mode, which connects the lamp straight to the PC (experimental)
- An icon drawn separately for small taskbar sizes, so it stays sharp
- Works tall, wide, full screen and minimized, and locks its controls until the lamp answers

Moving modes, timers and lamp settings need one Xiaomi sign-in.

**Before you download**
- The exe isn't code-signed, so Windows may warn about an unknown publisher. Compare its checksum with
  `DeskLamp.exe.sha256`: `Get-FileHash DeskLamp.exe`
- No Wi-Fi mode has been tested with a stand-in lamp only.
- The lamp can be paired with one PC or Apple Home at a time.
