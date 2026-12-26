"""Build a portable OBS Studio setup package from a saved StreamKit setup.

The package is a ZIP with an OBS scene collection, an OBS profile with the
configured stream destination, an obs-websocket configuration and short import
instructions. It is meant for a fresh portable OBS folder or as an import into
an existing OBS installation. The package contains the real stream key and OBS
WebSocket password; callers must treat the ZIP and its extracted files as
private.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from . import __version__
from .obs import ws_url
from .setup import SetupConfig, ingest_endpoints

OBS_SETUP_FILENAME = "streamkit-obs-setup.zip"
OBS_PROFILE_NAME = "StreamKit"
OBS_SCENE_COLLECTION_NAME = "StreamKit"
_TEXT_SOURCE_IDS = {"text_gdiplus_v2", "text_ft2_source_v2"}
_CANVAS_WIDTH = 1920
_CANVAS_HEIGHT = 1080
_DEFAULT_FONT_SIZE = 72

_SCENE_TEXT = {
    "brb": ("Be right back", "#0b0e12"),
    "connection_lost": ("Stream offline", "#1a1012"),
    "reconnecting": ("Reconnecting...", "#1a160d"),
}


def default_text_source_id(platform_name: Optional[str] = None) -> str:
    """Return the usable OBS text source id for the current (or given) OS."""
    name = sys.platform if platform_name is None else str(platform_name)
    return "text_gdiplus_v2" if name.lower().startswith("win") else "text_ft2_source_v2"


def _obs_uuid(label: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"streamkit-obs:{label}"))


def _obs_color(hex_color: str) -> int:
    """Convert ``#RRGGBB`` to the ABGR integer stored by OBS color sources."""
    value = hex_color.lstrip("#")
    if len(value) != 6:
        raise ValueError(f"invalid color: {hex_color!r}")
    red = int(value[0:2], 16)
    green = int(value[2:4], 16)
    blue = int(value[4:6], 16)
    return 0xFF000000 | (blue << 16) | (green << 8) | red


def _input_source(name: str, versioned_id: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    if versioned_id == "color_source_v3":
        kind = "color_source"
    elif versioned_id.startswith("text_gdiplus"):
        kind = "text_gdiplus"
    elif versioned_id.startswith("text_ft2_source"):
        kind = "text_ft2_source"
    else:
        kind = versioned_id.split("_v", 1)[0]
    return {
        "name": name,
        "uuid": _obs_uuid(f"source:{name}"),
        "id": kind,
        "versioned_id": versioned_id,
        "settings": settings,
        "filters": [],
        "flags": 0,
        "volume": 1.0,
        "balance": 0.5,
        "mixers": 0,
        "monitoring_type": 0,
        "sync": 0,
        "hotkeys": {},
        "muted": False,
        "enabled": True,
        "private_settings": {},
    }


def _text_position(text: str, font_size: int) -> Tuple[float, float]:
    # OBS scene items use top-left alignment by default (align=5). Estimate the
    # rendered text width so the placeholder text starts near the center.
    width = max(1, len(text)) * font_size * 0.55
    x = max(60.0, round((_CANVAS_WIDTH - width) / 2.0))
    y = max(60.0, round((_CANVAS_HEIGHT - font_size) / 2.0 - font_size * 0.15))
    return float(x), float(y)


def _scene_item(name: str, source_uuid: str, item_id: int, x: float, y: float) -> Dict[str, Any]:
    return {
        "name": name,
        "source_uuid": source_uuid,
        "visible": True,
        "locked": False,
        "rot": 0.0,
        "align": 5,
        "bounds_type": 0,
        "bounds_align": 0,
        "bounds_crop": False,
        "crop_left": 0,
        "crop_top": 0,
        "crop_right": 0,
        "crop_bottom": 0,
        "id": item_id,
        "group_item_backup": False,
        "pos": {"x": x, "y": y},
        "scale": {"x": 1.0, "y": 1.0},
        "scale_filter": "disable",
        "blend_method": "default",
        "blend_type": "normal",
    }


def _unique_name(base: str, taken: set) -> str:
    candidate = base
    index = 2
    while candidate in taken:
        candidate = f"{base} {index}"
        index += 1
    taken.add(candidate)
    return candidate


def _scene_source(name: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "name": name,
        "uuid": _obs_uuid(f"scene:{name}"),
        "id": "scene",
        "versioned_id": "scene",
        "settings": {
            "id_counter": len(items) + 1,
            "custom_size": False,
            "items": items,
        },
        "filters": [],
        "flags": 0,
        "volume": 1.0,
        "balance": 0.5,
        "mixers": 0,
        "monitoring_type": 0,
        "sync": 0,
        "hotkeys": {},
        "muted": False,
        "enabled": True,
        "private_settings": {},
    }


def build_obs_scene_collection(
    config: SetupConfig,
    *,
    text_source_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build an OBS scene collection with the four StreamKit scenes.

    The live scene is empty so the streamer can add camera or game capture
    sources. BRB, connection lost and reconnecting each get a dark background
    and a centered status text source. Scene names come from the saved setup so
    they match the StreamKit scene mappings.
    """
    if not isinstance(config, SetupConfig):
        raise ValueError("config must be a SetupConfig")
    source_id = text_source_id or default_text_source_id()
    if source_id not in _TEXT_SOURCE_IDS:
        raise ValueError("text_source_id must be text_gdiplus_v2 or text_ft2_source_v2")

    scene_names = {
        "live": config.live_scene,
        "brb": config.brb_scene,
        "connection_lost": config.connection_lost_scene,
        "reconnecting": config.reconnecting_scene,
    }
    if len(set(scene_names.values())) != len(scene_names):
        raise ValueError("scene names must be unique: live, BRB, connection lost and reconnecting scenes")
    taken = set(scene_names.values())
    inputs: List[Dict[str, Any]] = []
    scene_items: Dict[str, List[Dict[str, Any]]] = {"live": []}

    for key in ("brb", "connection_lost", "reconnecting"):
        text, background = _SCENE_TEXT[key]
        label = f"StreamKit {key.replace('_', ' ').title()}"
        background_name = _unique_name(f"{label} Background", taken)
        text_name = _unique_name(f"{label} Text", taken)
        background_source = _input_source(
            background_name,
            "color_source_v3",
            {"color": _obs_color(background), "width": _CANVAS_WIDTH, "height": _CANVAS_HEIGHT},
        )
        text_source = _input_source(
            text_name,
            source_id,
            {
                "text": text,
                "font": {"face": "Arial", "size": _DEFAULT_FONT_SIZE},
                "color1": 4294967295,
                "color2": 4294967295,
            },
        )
        inputs.extend([background_source, text_source])
        x, y = _text_position(text, _DEFAULT_FONT_SIZE)
        items = [
            _scene_item(
                background_name,
                background_source["uuid"],
                1,
                0.0,
                0.0,
            ),
            _scene_item(text_name, text_source["uuid"], 2, x, y),
        ]
        scene_items[key] = items

    sources: List[Dict[str, Any]] = []
    for key in ("live", "brb", "connection_lost", "reconnecting"):
        name = scene_names[key]
        sources.append(_scene_source(name, scene_items[key]))
    sources.extend(inputs)

    live_scene = scene_names["live"]
    return {
        "name": OBS_SCENE_COLLECTION_NAME,
        "current_scene": live_scene,
        "current_program_scene": live_scene,
        "scene_order": [{"name": scene_names[key]} for key in ("live", "brb", "connection_lost", "reconnecting")],
        "sources": sources,
        "groups": [],
        "transitions": [{"id": "fade_transition", "name": "Fade", "settings": {}}],
        "current_transition": "Fade",
        "transition_duration": 300,
        "quick_transitions": [],
        "modules": {},
        "saved_projectors": [],
        "version": 2,
    }


def _profile_basic_ini() -> str:
    return (
        "[General]\n"
        f"Name={OBS_PROFILE_NAME}\n"
        "\n"
        "[Output]\n"
        "Mode=Simple\n"
        "Reconnect=true\n"
        "RetryDelay=2\n"
        "MaxRetries=25\n"
        "DelayEnable=false\n"
        "BindIP=default\n"
        "IPFamily=IPv4+IPv6\n"
        "NewSocketLoopEnable=false\n"
        "LowLatencyEnable=false\n"
        "\n"
        "[Stream1]\n"
        "EnableMultitrackVideo=false\n"
        "IgnoreRecommended=false\n"
        "\n"
        "[SimpleOutput]\n"
        "VBitrate=4500\n"
        "ABitrate=160\n"
        "StreamEncoder=x264\n"
        "StreamAudioEncoder=aac\n"
        "Preset=veryfast\n"
        "RecQuality=Stream\n"
        "\n"
        "[Video]\n"
        f"BaseCX={_CANVAS_WIDTH}\n"
        f"BaseCY={_CANVAS_HEIGHT}\n"
        f"OutputCX={_CANVAS_WIDTH}\n"
        f"OutputCY={_CANVAS_HEIGHT}\n"
        "FPSType=0\n"
        "FPSCommon=30\n"
        "FPSNum=30\n"
        "FPSDen=1\n"
        "ScaleType=bicubic\n"
        "ColorFormat=NV12\n"
        "ColorSpace=709\n"
        "ColorRange=Partial\n"
        "\n"
        "[Audio]\n"
        "SampleRate=48000\n"
        "ChannelSetup=Stereo\n"
    )


def _user_ini() -> str:
    return (
        "[General]\n"
        "FirstRun=false\n"
        "\n"
        "[Basic]\n"
        f"Profile={OBS_PROFILE_NAME}\n"
        f"ProfileDir={OBS_PROFILE_NAME}\n"
        f"SceneCollection={OBS_SCENE_COLLECTION_NAME}\n"
        f"SceneCollectionFile={OBS_SCENE_COLLECTION_NAME}.json\n"
        "ConfigOnNewProfile=false\n"
    )


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _format_generated_at(value: Optional[datetime]) -> datetime:
    if value is None:
        return datetime.now(timezone.utc).replace(microsecond=0)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(microsecond=0)


def _readme_text(
    config: SetupConfig,
    scene_names: Dict[str, str],
    source_id: str,
    generated_at: datetime,
) -> str:
    primary = ingest_endpoints(config, reveal=True)["primary"]
    websocket = ws_url(config.obs_host, config.obs_port, config.obs_tls)
    auth_text = "with password authentication" if config.obs_password else "without password authentication"
    source_label = "Windows GDI+ text sources (text_gdiplus_v2)" if source_id == "text_gdiplus_v2" else "FreeType text sources (text_ft2_source_v2)"
    return f"""# StreamKit OBS setup package

Generated by StreamKit {__version__} on {generated_at.isoformat()}.

**Keep this package private.** It contains your real stream key and OBS
WebSocket settings. Do not upload it, commit it or share it in screenshots.

## Included scenes

The scene collection `StreamKit` contains these scenes:

- `{scene_names['live']}` (live scene) - empty, add your camera or game capture
- `{scene_names['brb']}` (BRB scene) - dark background and "Be right back" text
- `{scene_names['connection_lost']}` (connection lost scene) - dark background and "Stream offline" text
- `{scene_names['reconnecting']}` (reconnecting scene) - dark background and "Reconnecting..." text

The three standby scenes are ready to use. The live scene stays empty on purpose
so you can add your own camera, game capture or browser sources.

## Included settings

- OBS profile `StreamKit`: 1920x1080 at 30 fps, 4500 kbps video, 160 kbps audio,
  OBS custom RTMP server `{primary['obs_rtmp_server']}` with your saved stream key.
- obs-websocket server: enabled on port {config.obs_port}, {auth_text}, matching
  the StreamKit setup (address `{websocket}`).
- `stream-settings.txt`: readable RTMP, SRT and WebSocket settings for manual entry.
- Text sources were generated for {source_label}.

## Use with portable OBS

1. Close OBS completely.
2. Extract this ZIP.
3. Copy the `obs-studio` folder into the `config` folder of your portable OBS
   folder, so the files land in `<portable OBS>/config/obs-studio/`.
   On Windows, portable OBS uses this folder when `portable_mode.txt` exists in
   the OBS folder or when OBS is started with `--portable`.
4. Start OBS. On a fresh portable configuration, `user.ini` selects the
   `StreamKit` profile and scene collection automatically.

## Use with an existing OBS installation

1. Close OBS completely and back up your OBS configuration folder:
   `%APPDATA%\\obs-studio` on Windows, `~/Library/Application Support/obs-studio`
   on macOS, `~/.config/obs-studio` on Linux.
2. Copy these files into your OBS configuration folder:
   - `obs-studio/basic/scenes/StreamKit.json`
   - `obs-studio/basic/profiles/StreamKit/`
   - `obs-studio/plugin_config/obs-websocket/config.json`
3. Skip `obs-studio/user.ini` if you already use OBS, or merge its `[Basic]`
   section. Otherwise start OBS and choose the profile `StreamKit` and the scene
   collection `StreamKit` in the OBS menus.
4. Importing only the scene collection is also possible: in OBS open
   **Scene Collection -> Import** and choose `StreamKit.json`.

## After opening OBS

- Open `{scene_names['live']}` and add your camera, game capture or other live sources.
- Check **Settings -> Stream** if you want to stream from OBS. The profile already
  uses Custom RTMP with `{primary['obs_rtmp_server']}` and your saved stream key.
- Check **Tools -> WebSocket Server Settings** if OBS does not connect to
  StreamKit. The generated settings enable the server on port {config.obs_port}.
- Run `streamkit setup verify` or use the dashboard verification after OBS is running.

This package does not contain the OBS Studio installer or binaries.
"""


def _stream_settings_text(config: SetupConfig, generated_at: datetime) -> str:
    endpoints = ingest_endpoints(config, reveal=True)
    lines = [
        "StreamKit stream settings",
        "KEEP PRIVATE - contains your stream keys and OBS WebSocket password",
        f"Generated: {generated_at.isoformat()}",
        "",
        "OBS custom stream settings:",
        f"  Server: {endpoints['primary']['obs_rtmp_server']}",
        f"  Stream key: {endpoints['primary']['obs_stream_key']}",
        "",
        "RTMP publish URL:",
        f"  {endpoints['primary']['rtmp_url']}",
        "",
        "SRT publish URL (for SRT encoders):",
        f"  {endpoints['primary']['srt_url']}",
    ]
    backup = endpoints.get("backup")
    if backup:
        lines.extend(
            [
                "",
                "Backup RTMP publish URL:",
                f"  {backup['rtmp_url']}",
                "",
                "Backup SRT publish URL:",
                f"  {backup['srt_url']}",
            ]
        )
    lines.extend(
        [
            "",
            "OBS WebSocket:",
            f"  Address: {ws_url(config.obs_host, config.obs_port, config.obs_tls)}",
            f"  Port: {config.obs_port}",
            f"  Password: {config.obs_password if config.obs_password else '(none)'}",
            "",
        ]
    )
    return "\n".join(lines)


def build_obs_setup_files(
    config: SetupConfig,
    *,
    text_source_id: Optional[str] = None,
    generated_at: Optional[datetime] = None,
) -> Dict[str, bytes]:
    """Return the files of the portable OBS setup package as relative paths -> bytes."""
    if not isinstance(config, SetupConfig):
        raise ValueError("config must be a SetupConfig")
    source_id = text_source_id or default_text_source_id()
    timestamp = _format_generated_at(generated_at)
    endpoints = ingest_endpoints(config, reveal=True)
    primary = endpoints["primary"]
    scene_names = {
        "live": config.live_scene,
        "brb": config.brb_scene,
        "connection_lost": config.connection_lost_scene,
        "reconnecting": config.reconnecting_scene,
    }
    scene_collection = build_obs_scene_collection(config, text_source_id=source_id)
    profile_dir = f"obs-studio/basic/profiles/{OBS_PROFILE_NAME}"
    service = {
        "type": "rtmp_custom",
        "settings": {
            "server": primary["obs_rtmp_server"],
            "key": primary["obs_stream_key"],
            "use_auth": False,
        },
    }
    websocket = {
        "first_load": False,
        "server_enabled": True,
        "server_port": config.obs_port,
        "alerts_enabled": False,
        "auth_required": bool(config.obs_password),
        "server_password": config.obs_password,
    }
    files: Dict[str, bytes] = {
        "README.md": _readme_text(config, scene_names, source_id, timestamp).encode("utf-8"),
        "stream-settings.txt": _stream_settings_text(config, timestamp).encode("utf-8"),
        f"{profile_dir}/basic.ini": _profile_basic_ini().encode("utf-8"),
        f"{profile_dir}/service.json": _json_bytes(service),
        f"obs-studio/basic/scenes/{OBS_SCENE_COLLECTION_NAME}.json": _json_bytes(scene_collection),
        "obs-studio/plugin_config/obs-websocket/config.json": _json_bytes(websocket),
        "obs-studio/user.ini": _user_ini().encode("utf-8"),
    }
    manifest = {
        "format": 1,
        "package": "streamkit-obs-setup",
        "generated_at": timestamp.isoformat(),
        "streamkit_version": __version__,
        "profile": OBS_PROFILE_NAME,
        "scene_collection": OBS_SCENE_COLLECTION_NAME,
        "scenes": scene_names,
        "text_source_id": source_id,
        "stream": {
            "protocol": "rtmp",
            "server": primary["obs_rtmp_server"],
        },
        "obs_websocket": {
            "host": config.obs_host,
            "port": config.obs_port,
            "tls": config.obs_tls,
            "auth_required": bool(config.obs_password),
        },
        "secrets_included": True,
        "private": True,
        "files": sorted(files) + ["manifest.json"],
    }
    files["manifest.json"] = _json_bytes(manifest)
    return files


def build_obs_setup_zip(
    config: SetupConfig,
    *,
    text_source_id: Optional[str] = None,
    generated_at: Optional[datetime] = None,
) -> bytes:
    """Build the portable OBS setup ZIP in memory."""
    timestamp = _format_generated_at(generated_at)
    date_time = (
        timestamp.year,
        timestamp.month,
        timestamp.day,
        timestamp.hour,
        timestamp.minute,
        timestamp.second,
    )
    files = build_obs_setup_files(config, text_source_id=text_source_id, generated_at=timestamp)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, files[name])
    return buffer.getvalue()


def write_obs_setup_zip(
    config: SetupConfig,
    path: Union[str, Path],
    *,
    force: bool = False,
    text_source_id: Optional[str] = None,
    generated_at: Optional[datetime] = None,
) -> Path:
    """Write the portable OBS setup ZIP, refusing to overwrite unless ``force``."""
    target = Path(path)
    if target.exists() and not force:
        raise FileExistsError(f"refusing to overwrite existing file {target}; pass --force to overwrite")
    payload = build_obs_setup_zip(config, text_source_id=text_source_id, generated_at=generated_at)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".streamkit-obs-", suffix=".zip", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        try:
            os.chmod(temp_name, 0o600)
        except OSError:
            pass
        os.replace(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return target
