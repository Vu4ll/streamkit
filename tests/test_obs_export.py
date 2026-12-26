import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from streamkit.obs_export import (
    OBS_SETUP_FILENAME,
    build_obs_scene_collection,
    build_obs_setup_files,
    build_obs_setup_zip,
    default_text_source_id,
    write_obs_setup_zip,
)
from streamkit.setup import SetupConfig


def make_config():
    return SetupConfig(
        deployment="vps",
        source="obs",
        preferred_protocol="rtmp",
        advertise_host="relay.example.com",
        rtmp_port=1935,
        srt_port=8890,
        srt_min_latency_ms=120,
        stream_key="obs-export-secret-key-1234",
        backup_stream_key="obs-export-backup-key-5678",
        obs_host="127.0.0.1",
        obs_port=4456,
        obs_password="obs-export-password",
        live_scene="Live Program",
        brb_scene="Be Right Back",
        connection_lost_scene="Signal Lost",
        reconnecting_scene="Reconnecting Soon",
    )


def read_zip(payload):
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


class ObsExportTests(unittest.TestCase):
    def test_scene_collection_has_all_configured_scenes_and_valid_references(self):
        config = make_config()
        collection = build_obs_scene_collection(config, text_source_id="text_gdiplus_v2")
        self.assertEqual(collection["name"], "StreamKit")
        self.assertEqual(collection["version"], 2)
        self.assertEqual(collection["current_scene"], "Live Program")
        self.assertEqual(collection["current_program_scene"], "Live Program")
        self.assertEqual(
            [item["name"] for item in collection["scene_order"]],
            ["Live Program", "Be Right Back", "Signal Lost", "Reconnecting Soon"],
        )
        names = [source["name"] for source in collection["sources"]]
        self.assertEqual(len(names), len(set(names)))
        by_name = {source["name"]: source for source in collection["sources"]}
        by_uuid = {source["uuid"]: source for source in collection["sources"]}
        scenes = [source for source in collection["sources"] if source["id"] == "scene"]
        self.assertEqual([scene["name"] for scene in scenes], [item["name"] for item in collection["scene_order"]])
        self.assertEqual(by_name["Live Program"]["settings"]["items"], [])

        expected_text = {
            "Be Right Back": "Be right back",
            "Signal Lost": "Stream offline",
            "Reconnecting Soon": "Reconnecting...",
        }
        for scene_name, text in expected_text.items():
            items = by_name[scene_name]["settings"]["items"]
            self.assertEqual(len(items), 2)
            self.assertEqual(by_name[scene_name]["settings"]["id_counter"], 3)
            for item in items:
                self.assertTrue(item["visible"])
                self.assertFalse(item["locked"])
                self.assertIn(item["source_uuid"], by_uuid)
                self.assertEqual(by_uuid[item["source_uuid"]]["name"], item["name"])
            background = by_uuid[items[0]["source_uuid"]]
            text_source = by_uuid[items[1]["source_uuid"]]
            self.assertEqual(background["versioned_id"], "color_source_v3")
            self.assertIsInstance(background["settings"]["color"], int)
            self.assertEqual(background["settings"]["width"], 1920)
            self.assertEqual(background["settings"]["height"], 1080)
            self.assertEqual(text_source["versioned_id"], "text_gdiplus_v2")
            self.assertEqual(text_source["id"], "text_gdiplus")
            self.assertEqual(text_source["settings"]["text"], text)
            self.assertEqual(text_source["settings"]["font"]["size"], 72)
            self.assertGreater(items[1]["pos"]["x"], 0)
            self.assertEqual(items[0]["pos"], {"x": 0.0, "y": 0.0})
            self.assertEqual(items[0]["scale"], {"x": 1.0, "y": 1.0})

    def test_text_source_defaults_follow_platform(self):
        self.assertEqual(default_text_source_id("win32"), "text_gdiplus_v2")
        self.assertEqual(default_text_source_id("linux"), "text_ft2_source_v2")
        self.assertEqual(default_text_source_id("darwin"), "text_ft2_source_v2")
        config = make_config()
        collection = build_obs_scene_collection(config, text_source_id="text_ft2_source_v2")
        text_sources = [s for s in collection["sources"] if s["versioned_id"] == "text_ft2_source_v2"]
        self.assertEqual(len(text_sources), 3)
        self.assertEqual(text_sources[0]["id"], "text_ft2_source")
        with self.assertRaises(ValueError):
            build_obs_scene_collection(config, text_source_id="browser_source")

    def test_duplicate_scene_names_are_rejected(self):
        config = make_config()
        config = replace(config, brb_scene=config.live_scene)
        with self.assertRaises(ValueError) as context:
            build_obs_scene_collection(config)
        self.assertIn("unique", str(context.exception))

    def test_package_contains_profile_websocket_scenes_and_private_settings(self):
        config = make_config()
        generated_at = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
        payload = build_obs_setup_zip(
            config,
            text_source_id="text_gdiplus_v2",
            generated_at=generated_at,
        )
        files = read_zip(payload)
        self.assertEqual(
            set(files),
            {
                "README.md",
                "manifest.json",
                "stream-settings.txt",
                "obs-studio/basic/profiles/StreamKit/basic.ini",
                "obs-studio/basic/profiles/StreamKit/service.json",
                "obs-studio/basic/scenes/StreamKit.json",
                "obs-studio/plugin_config/obs-websocket/config.json",
                "obs-studio/user.ini",
            },
        )

        manifest = json.loads(files["manifest.json"].decode("utf-8"))
        self.assertEqual(manifest["format"], 1)
        self.assertEqual(manifest["package"], "streamkit-obs-setup")
        self.assertEqual(manifest["generated_at"], "2026-12-26T12:00:00+00:00")
        self.assertEqual(manifest["scenes"]["live"], "Live Program")
        self.assertEqual(manifest["scenes"]["brb"], "Be Right Back")
        self.assertEqual(manifest["scenes"]["connection_lost"], "Signal Lost")
        self.assertEqual(manifest["scenes"]["reconnecting"], "Reconnecting Soon")
        self.assertEqual(manifest["profile"], "StreamKit")
        self.assertEqual(manifest["text_source_id"], "text_gdiplus_v2")
        self.assertEqual(manifest["stream"], {"protocol": "rtmp", "server": "rtmp://relay.example.com:1935/"})
        self.assertEqual(
            manifest["obs_websocket"],
            {"host": "127.0.0.1", "port": 4456, "tls": False, "auth_required": True},
        )
        self.assertTrue(manifest["secrets_included"])
        self.assertTrue(manifest["private"])

        # Public-facing documentation and manifest never contain raw secrets.
        for name in ("README.md", "manifest.json"):
            text = files[name].decode("utf-8")
            for secret in (config.stream_key, config.backup_stream_key, config.obs_password):
                self.assertNotIn(secret, text)
        readme = files["README.md"].decode("utf-8")
        self.assertIn("portable OBS", readme)
        self.assertIn("Scene Collection -> Import", readme)
        self.assertIn("Keep this package private", readme)
        for scene_name in ("Live Program", "Be Right Back", "Signal Lost", "Reconnecting Soon"):
            self.assertIn(scene_name, readme)

        service = json.loads(files["obs-studio/basic/profiles/StreamKit/service.json"].decode("utf-8"))
        self.assertEqual(service["type"], "rtmp_custom")
        self.assertEqual(service["settings"]["server"], "rtmp://relay.example.com:1935/")
        self.assertEqual(service["settings"]["key"], config.stream_key)
        self.assertFalse(service["settings"]["use_auth"])

        websocket = json.loads(
            files["obs-studio/plugin_config/obs-websocket/config.json"].decode("utf-8")
        )
        self.assertEqual(
            websocket,
            {
                "first_load": False,
                "server_enabled": True,
                "server_port": 4456,
                "alerts_enabled": False,
                "auth_required": True,
                "server_password": config.obs_password,
            },
        )

        basic_ini = files["obs-studio/basic/profiles/StreamKit/basic.ini"].decode("utf-8")
        self.assertIn("Name=StreamKit", basic_ini)
        self.assertIn("StreamEncoder=x264", basic_ini)
        self.assertIn("BaseCX=1920", basic_ini)
        self.assertIn("BaseCY=1080", basic_ini)
        self.assertIn("FPSCommon=30", basic_ini)
        self.assertIn("VBitrate=4500", basic_ini)

        user_ini = files["obs-studio/user.ini"].decode("utf-8")
        self.assertIn("Profile=StreamKit", user_ini)
        self.assertIn("SceneCollection=StreamKit", user_ini)
        self.assertIn("SceneCollectionFile=StreamKit.json", user_ini)

        settings_text = files["stream-settings.txt"].decode("utf-8")
        self.assertIn("rtmp://relay.example.com:1935/", settings_text)
        self.assertIn(config.stream_key, settings_text)
        self.assertIn(config.backup_stream_key, settings_text)
        self.assertIn("publish:" + config.stream_key, settings_text)
        self.assertIn("srt://relay.example.com:8890", settings_text)
        self.assertIn("ws://127.0.0.1:4456", settings_text)
        self.assertIn(config.obs_password, settings_text)

        scene_collection = json.loads(
            files["obs-studio/basic/scenes/StreamKit.json"].decode("utf-8")
        )
        self.assertEqual(
            [item["name"] for item in scene_collection["scene_order"]],
            ["Live Program", "Be Right Back", "Signal Lost", "Reconnecting Soon"],
        )

    def test_websocket_without_password_disables_auth(self):
        config = replace(make_config(), obs_password="")
        websocket = json.loads(
            build_obs_setup_files(config, text_source_id="text_gdiplus_v2")[
                "obs-studio/plugin_config/obs-websocket/config.json"
            ].decode("utf-8")
        )
        self.assertFalse(websocket["auth_required"])
        self.assertEqual(websocket["server_password"], "")

    def test_write_zip_refuses_overwrite_unless_forced(self):
        config = make_config()
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / OBS_SETUP_FILENAME
            written = write_obs_setup_zip(
                config,
                target,
                text_source_id="text_gdiplus_v2",
                generated_at=datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(written, target)
            first = target.read_bytes()
            self.assertTrue(zipfile.is_zipfile(target))
            with self.assertRaises(FileExistsError) as context:
                write_obs_setup_zip(config, target)
            self.assertIn("refusing to overwrite", str(context.exception))
            write_obs_setup_zip(
                config,
                target,
                force=True,
                text_source_id="text_gdiplus_v2",
                generated_at=datetime(2026, 12, 26, 13, 0, 0, tzinfo=timezone.utc),
            )
            self.assertNotEqual(first, target.read_bytes())
            manifest = json.loads(read_zip(target.read_bytes())["manifest.json"].decode("utf-8"))
            self.assertEqual(manifest["generated_at"], "2026-12-26T13:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
