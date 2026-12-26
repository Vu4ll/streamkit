# OBS configuration

Connect OBS Studio to your StreamKit relay and to the dashboard's setup checks.

## 1. Enable the OBS WebSocket server

In OBS open **Tools → WebSocket Server Settings** (the exact menu name can differ slightly by OBS version).

- Enable **Enable WebSocket server**.
- Note the port. The default is `4455`.
- Set a password, or copy the one OBS generated.
- Keep TLS off unless you have a trusted certificate. OBS uses a self-signed certificate by default.

## 2. Fill in setup step 4

In the StreamKit dashboard open **Setup → Connect OBS**:

- **OBS WebSocket address**: `127.0.0.1` if OBS runs on the same computer as StreamKit. If OBS runs on another computer, enter that computer's IP or hostname.
- **Port**: `4455` unless you changed it in OBS.
- **Secure password**: type the OBS WebSocket password. It is sent to your local StreamKit backend, masked in the browser, and never returned in setup API responses or diagnostic reports.
- Leave **Use TLS** off unless OBS uses a trusted certificate.

Choose **Test OBS connection & discover scenes**. A successful test shows the obs-websocket version, the current program scene and the scene names OBS returned. The scene names become suggestions in setup step 5.

The connection test uses a real obs-websocket 5 handshake and a `GetSceneList` request. It was tested against a local test server, not a live OBS instance, in the onboarding work. If the test fails, see [Troubleshooting](troubleshooting.md#obs-websocket-problems).

## 3. Send OBS to the relay

In OBS open **Settings → Stream**:

- **Service**: Custom
- **Server**: use the wizard's **OBS server** value, for example `rtmp://127.0.0.1:1935/`
- **Stream key**: use the wizard's **OBS stream key** copy button

The copy button reveals the stream key only in the browser clipboard. Do not paste it into screenshots or public reports.

After starting the stream, check **Test stream instructions** from setup step 6. For a local relay, open `http://127.0.0.1:9997/v3/paths/list` on the relay computer and check that your configured path reports `ready: true`.

OBS also supports SRT output in versions with the SRT output feature. The generated relay accepts SRT, but check your OBS version's SRT settings and use the full SRT URL from step 3. This guide does not claim a specific OBS version was tested for SRT output.

## 4. Map scenes for automation

In setup step 5 choose scene names for:

- Live scene
- BRB scene
- Connection lost scene
- Reconnecting scene

These mappings are saved for the reliability engine. The setup wizard validates the connection and discovers scenes; it does not send live scene-switch commands to OBS yet. Keep that limitation in mind when testing automation.

## 5. Use the generated OBS setup package

When a setup is saved, StreamKit can generate a private `streamkit-obs-setup.zip` from the dashboard Verify step (**Download OBS setup package**) or with `streamkit setup obs-export --out PATH`.

It contains a scene collection with all four configured scene names, an OBS profile with 1080p30 defaults and your saved RTMP server and stream key, an obs-websocket `config.json` matching your saved port and password, readable settings in `stream-settings.txt`, and a `README.md` with exact copy steps.

- **Fresh portable OBS:** close OBS, extract the ZIP and copy its `obs-studio` folder into `<portable OBS>/config/`. On Windows, portable OBS uses that folder when `portable_mode.txt` exists in the OBS folder or when OBS starts with `--portable`. The included `user.ini` selects the `StreamKit` profile and scene collection.
- **Existing OBS:** close OBS, back up your OBS config folder and copy the scene collection, profile folder and obs-websocket config as described in the ZIP's `README.md`. You can also import only the scene collection through **Scene Collection → Import** and select the profile manually.

The live scene is empty so you can add your camera or game capture. The BRB, connection lost and reconnecting scenes contain a dark background and status text. The package is generated for the operating system of the StreamKit machine; Windows gets GDI+ text sources and macOS/Linux gets FreeType text sources. OBS Studio itself is not included in the ZIP.

The package contains your real stream key and OBS WebSocket password. Keep it private; do not use **Export safe configuration** or the diagnostic report when you need a shareable file.

## Common OBS settings that cause failures

- WebSocket server disabled in OBS → connection refused or timeout.
- Wrong password → authentication failed. Re-enter the password in setup step 4 and test again.
- Different port in OBS and StreamKit → connection refused or timeout.
- TLS enabled in StreamKit while OBS uses a self-signed certificate → TLS error. Turn TLS off.
- Windows Firewall blocking OBS on another computer → timeout. Allow OBS on the private network.
- OBS on another computer: `127.0.0.1` points to the StreamKit computer, not the OBS computer. Use the OBS computer's LAN IP.
