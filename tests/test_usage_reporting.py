# Copyright (c) 2022 Daniel McCoy Stephenson
# Apache License 2.0
"""Tests for the usage-reporting wiring: the settings block in
src/config/settings.json, the one-time notice, the opt-out, and the startup
event arriving at a loopback stub. Nothing here contacts the real service."""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

# Add src to path to import modules
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import usage_reporting  # noqa: E402
from usage_reporting import (  # noqa: E402
    APPLICATION,
    DEFAULT_ENDPOINT,
    DEFAULT_KEY,
    FIRST_RUN_NOTICE,
    FIRST_RUN_NOTICE_BROWSER,
    FIRST_RUN_NOTICE_OFF_BY_SETTINGS,
    SETTINGS_FILE,
    buildClient,
    installIdFile,
    loadSettings,
    readVersion,
    startUsageReporting,
)


def stubServer(requests, arrived):
    """A loopback trace stand-in that records every POST and answers 201."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            requests.append(
                {
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "body": json.loads(self.rfile.read(length).decode("utf-8")),
                }
            )
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()
            arrived.set()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


_ENV_VARS = ("TRACE_USAGE_REPORTING", "DO_NOT_TRACK", "TRACE_INSTALL_ID")


class UsageReportingTestCase(unittest.TestCase):
    def setUp(self):
        # The machine running the tests may itself have opted out through
        # the client-wide variables; every test starts from a clean slate.
        self.tempDir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempDir.cleanup)
        scrubbed = {k: v for k, v in os.environ.items() if k not in _ENV_VARS}
        # An enabled client keeps its installation ID under the user data
        # dir; every candidate for that dir points into the temp dir.
        for variable in ("HOME", "USERPROFILE", "APPDATA", "XDG_DATA_HOME"):
            scrubbed[variable] = os.path.join(self.tempDir.name, "userdata")
        patcher = mock.patch.dict(os.environ, scrubbed, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settingsFile = os.path.join(self.tempDir.name, "settings.json")
        self.logged = []

    def log(self, message):
        self.logged.append(message)

    def readSettingsFile(self):
        with open(self.settingsFile, "r") as f:
            return json.load(f)

    def writeSettingsFile(self, settings):
        with open(self.settingsFile, "w") as f:
            json.dump(settings, f)


class TestSettings(UsageReportingTestCase):
    def test_first_run_writes_defaults_and_shows_the_notice_once(self):
        section = loadSettings(self.settingsFile, self.log)

        self.assertEqual(
            {"enabled": True, "endpoint": DEFAULT_ENDPOINT, "key": DEFAULT_KEY},
            section,
        )
        self.assertEqual([FIRST_RUN_NOTICE], self.logged)
        self.assertEqual({"usage_reporting": section}, self.readSettingsFile())

        self.logged.clear()
        secondRun = loadSettings(self.settingsFile, self.log)

        self.assertEqual(section, secondRun)
        self.assertEqual([], self.logged, "the notice must not be shown twice")

    def test_the_browser_build_shows_a_short_notice(self):
        with mock.patch.object(usage_reporting.sys, "platform", "emscripten"):
            section = loadSettings(self.settingsFile, self.log)
        self.assertTrue(section["enabled"])
        self.assertEqual([FIRST_RUN_NOTICE_BROWSER], self.logged)
        self.assertLess(len(FIRST_RUN_NOTICE_BROWSER), 110)
        self.assertIn("counted", FIRST_RUN_NOTICE_BROWSER)
        self.assertIn(usage_reporting.DETAILS_URL, FIRST_RUN_NOTICE_BROWSER)
        # No installation ID is made in the browser, so none is claimed.
        self.assertNotIn("installation ID", FIRST_RUN_NOTICE_BROWSER)

    def test_notice_names_the_program_the_service_the_opt_outs_and_the_details(self):
        self.assertIn("Kreatures sends a startup event", FIRST_RUN_NOTICE)
        self.assertIn("random installation ID", FIRST_RUN_NOTICE)
        self.assertIn("trace.danielstephenson.dev", FIRST_RUN_NOTICE)
        self.assertIn('"usage_reporting": {"enabled": false}', FIRST_RUN_NOTICE)
        self.assertIn("src/config/settings.json", FIRST_RUN_NOTICE)
        self.assertIn("TRACE_USAGE_REPORTING=off", FIRST_RUN_NOTICE)
        self.assertIn(
            "https://danielstephenson.dev/usage-reporting",
            FIRST_RUN_NOTICE,
        )
        self.assertNotIn("\n", FIRST_RUN_NOTICE)

    def test_a_first_run_under_do_not_track_writes_nothing_and_says_nothing(self):
        with mock.patch.dict(os.environ, {"DO_NOT_TRACK": "1"}):
            section = loadSettings(self.settingsFile, self.log)

        self.assertEqual(usage_reporting.defaultSettings(), section)
        self.assertEqual([], self.logged)
        self.assertFalse(os.path.exists(self.settingsFile))

        # The next launch without the variable is the real first run.
        section = loadSettings(self.settingsFile, self.log)

        self.assertEqual([FIRST_RUN_NOTICE], self.logged)
        self.assertEqual({"usage_reporting": section}, self.readSettingsFile())

    def test_settings_file_lives_in_the_config_directory(self):
        self.assertEqual("settings.json", os.path.basename(SETTINGS_FILE))
        self.assertEqual("config", os.path.basename(os.path.dirname(SETTINGS_FILE)))

    def test_other_settings_in_an_existing_file_are_preserved(self):
        self.writeSettingsFile({"other": {"kept": 1}})

        loadSettings(self.settingsFile, self.log)

        self.assertEqual(
            {
                "other": {"kept": 1},
                "usage_reporting": usage_reporting.defaultSettings(),
            },
            self.readSettingsFile(),
        )
        self.assertEqual([FIRST_RUN_NOTICE], self.logged)

    def test_an_existing_block_is_returned_as_is_without_a_notice(self):
        self.writeSettingsFile({"usage_reporting": {"enabled": False}})

        section = loadSettings(self.settingsFile, self.log)

        self.assertEqual({"enabled": False}, section)
        self.assertEqual([], self.logged)
        self.assertEqual(
            {"usage_reporting": {"enabled": False}}, self.readSettingsFile()
        )

    def test_a_corrupt_file_disables_reporting_and_is_not_overwritten(self):
        with open(self.settingsFile, "w") as f:
            f.write("{not json")

        section = loadSettings(self.settingsFile, self.log)

        self.assertIsNone(section)
        self.assertEqual(1, len(self.logged))
        self.assertIn("usage reporting is off", self.logged[0])
        with open(self.settingsFile, "r") as f:
            self.assertEqual("{not json", f.read())

    def test_a_non_object_block_is_read_as_the_switch_and_never_overwritten(self):
        for block, expected in (
            (False, False),
            ("off", False),
            ("false", False),
            (0, False),
            (None, False),
            ([], False),
            (True, True),
            ("on", True),
        ):
            with self.subTest(block=block):
                self.writeSettingsFile({"usage_reporting": block, "other": 1})

                section = loadSettings(self.settingsFile, self.log)

                self.assertEqual({"enabled": expected}, section)
                self.assertEqual([], self.logged)
                self.assertEqual(
                    {"usage_reporting": block, "other": 1}, self.readSettingsFile()
                )

    def test_an_opt_out_written_under_a_near_miss_name_is_an_opt_out(self):
        # these used to be ignored, so the default block (on) was written next to them
        for settings in (
            {"usage-reporting": {"enabled": False}},
            {"usageReporting": {"enabled": "off"}},
            {"UsageReporting": {"enabled": "false"}},
            {"usage-reporting": "off"},
            {"usage_reporting": {"enabled": True, "enable": False}},
            {"usage_reporting": {"enabled": True, "Enabled": "no"}},
            {"usage_reporting": {"enabled": True, "disabled": True}},
            {"usage_reporting": True, "usageReporting": False},
        ):
            with self.subTest(settings=settings):
                self.logged.clear()
                self.writeSettingsFile(settings)

                client = buildClient(loadSettings(self.settingsFile, self.log))

                self.assertFalse(client.enabled)
                self.assertNotIn(FIRST_RUN_NOTICE, self.logged)

    def test_near_miss_names_that_say_on_are_not_an_opt_out(self):
        for settings in (
            {"usage-reporting": {"enabled": True}},
            {"usageReporting": "on"},
            {"usage_reporting": {"enabled": True, "enable": "yes"}},
            {"usage_reporting": {"enabled": True, "disabled": False}},
            {"usage_reporting": {"enabled": True, "disabled": "no"}},
        ):
            with self.subTest(settings=settings):
                self.writeSettingsFile(settings)

                client = buildClient(loadSettings(self.settingsFile, self.log))
                try:
                    self.assertTrue(client.enabled)
                finally:
                    client.close()

    def test_a_first_run_over_a_near_miss_opt_out_writes_the_real_switch_off(self):
        self.writeSettingsFile({"usage-reporting": {"enabled": False}})

        loadSettings(self.settingsFile, self.log)
        client = buildClient(loadSettings(self.settingsFile, self.log))

        self.assertFalse(client.enabled)
        written = self.readSettingsFile()
        self.assertIs(False, written["usage_reporting"]["enabled"])
        self.assertEqual({"enabled": False}, written["usage-reporting"])
        self.assertEqual([FIRST_RUN_NOTICE_OFF_BY_SETTINGS], self.logged)

    def test_a_non_object_file_disables_reporting(self):
        self.writeSettingsFile([1, 2, 3])

        self.assertIsNone(loadSettings(self.settingsFile, self.log))

    def test_an_unwritable_file_still_returns_defaults_and_says_so(self):
        unwritable = os.path.join(self.tempDir.name, "missing", "settings.json")

        section = loadSettings(unwritable, self.log)

        self.assertEqual(usage_reporting.defaultSettings(), section)
        self.assertEqual(2, len(self.logged))
        self.assertEqual(FIRST_RUN_NOTICE, self.logged[0])
        self.assertIn("shown again next time", self.logged[1])


class TestBuildClient(UsageReportingTestCase):
    def test_none_settings_give_a_disabled_client(self):
        self.assertFalse(buildClient(None).enabled)

    def test_opt_out_gives_a_disabled_client(self):
        client = buildClient({"enabled": False})

        self.assertFalse(client.enabled)
        self.assertEqual("config", client.disabled_reason)

    def test_enabled_fails_closed(self):
        for enabled in (False, "false", "False", "off", "no", "0", 0, None, "", "disabled", [], {}):
            with self.subTest(enabled=enabled):
                client = buildClient({"enabled": enabled, "key": "k"})

                self.assertFalse(client.enabled)
                self.assertEqual("config", client.disabled_reason)

    def test_a_block_without_enabled_is_off(self):
        client = buildClient({"key": "k"})

        self.assertFalse(client.enabled)
        self.assertEqual("config", client.disabled_reason)

    def test_clear_on_values_keep_reporting_on(self):
        for enabled in (True, "true", "TRUE", "on", "yes", "1"):
            with self.subTest(enabled=enabled):
                client = buildClient({"enabled": enabled, "key": "k"})
                self.addCleanup(client.close)

                self.assertTrue(client.enabled)

    def test_the_environment_fails_closed_on_unclear_values(self):
        for variable, value in (
            ("TRACE_USAGE_REPORTING", "disabled"),
            ("TRACE_USAGE_REPORTING", "nope"),
            ("DO_NOT_TRACK", "anything"),
        ):
            with self.subTest(variable=variable, value=value):
                with mock.patch.dict(os.environ, {variable: value}):
                    client = buildClient({"enabled": True, "key": "k"})

                self.assertFalse(client.enabled)
                self.assertEqual("environment", client.disabled_reason)

    def test_the_environment_wins_over_settings_saying_on(self):
        for variable, value in (
            ("TRACE_USAGE_REPORTING", "off"),
            ("TRACE_USAGE_REPORTING", "FALSE"),
            ("TRACE_USAGE_REPORTING", "0"),
            ("DO_NOT_TRACK", "1"),
            ("DO_NOT_TRACK", "true"),
        ):
            with self.subTest(variable=variable, value=value):
                with mock.patch.dict(os.environ, {variable: value}):
                    client = buildClient({"enabled": True, "key": "k"})

                self.assertFalse(client.enabled)
                self.assertEqual("environment", client.disabled_reason)

    def test_defaults_give_an_enabled_client(self):
        client = buildClient({"enabled": True})
        self.addCleanup(client.close)

        self.assertTrue(client.enabled)

    def test_missing_endpoint_and_key_fall_back_to_the_defaults(self):
        client = buildClient({"enabled": True, "endpoint": "", "key": None})
        self.addCleanup(client.close)

        self.assertTrue(client.enabled)
        self.assertEqual(DEFAULT_ENDPOINT + "/api/metrics", client._endpoint)
        self.assertEqual(DEFAULT_KEY, client._key)

    def test_a_failure_building_the_client_gives_a_disabled_client(self):
        with mock.patch.object(
            usage_reporting, "installIdFile", side_effect=OSError("no data dir")
        ):
            client = buildClient({"enabled": True, "key": "k"})

        self.assertFalse(client.enabled)
        self.assertEqual("http://disabled.invalid/api/metrics", client._endpoint)

    def test_an_empty_key_with_no_default_would_disable_but_the_default_is_set(self):
        self.assertTrue(DEFAULT_KEY)
        self.assertEqual("Kreatures", APPLICATION)


class TestVersion(UsageReportingTestCase):
    def test_version_comes_from_version_txt_at_the_repository_root(self):
        expected = os.path.join(os.path.dirname(__file__), "..", "version.txt")
        with open(expected, "r") as f:
            self.assertEqual(f.read().strip(), readVersion())

    def test_a_missing_version_file_gives_none(self):
        self.assertIsNone(readVersion("/nonexistent/version.txt"))

    def test_the_installation_id_is_kept_under_the_user_data_dir_and_reused(self):
        xdg = os.path.join(self.tempDir.name, "xdg")
        with mock.patch.object(usage_reporting.sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"XDG_DATA_HOME": xdg}):
            first = buildClient({"enabled": True, "key": "k"})
            second = buildClient({"enabled": True, "key": "k"})
        first.close()
        second.close()
        with open(os.path.join(xdg, "kreatures", "trace-install-id"), "r") as f:
            self.assertEqual(first.install_id, f.readline().strip())
        self.assertTrue(first.install_id)
        self.assertEqual(first.install_id, second.install_id)

    def test_trace_install_id_wins_over_the_file(self):
        with mock.patch.dict(os.environ, {"TRACE_INSTALL_ID": "pinned-id"}):
            client = buildClient({"enabled": True, "key": "k"})
        client.close()
        self.assertEqual("pinned-id", client.install_id)
        self.assertFalse(os.path.exists(installIdFile()))

    def test_the_installation_id_file_follows_the_platform(self):
        with mock.patch.dict(os.environ, {"HOME": "/h", "APPDATA": "/appdata"}):
            os.environ.pop("XDG_DATA_HOME", None)
            for platform, expected in (
                ("linux", os.path.join("/h", ".local", "share", "kreatures", "trace-install-id")),
                ("darwin", os.path.join("/h", "Library", "Application Support", "kreatures",
                                        "trace-install-id")),
                ("win32", os.path.join("/appdata", "kreatures", "trace-install-id")),
                ("emscripten", None),
            ):
                with mock.patch.object(usage_reporting.sys, "platform", platform):
                    self.assertEqual(expected, installIdFile(), platform)

    def test_a_missing_version_file_still_builds_a_client(self):
        with mock.patch.object(usage_reporting, "readVersion", return_value=None):
            self.assertEqual("unknown", usage_reporting.programVersion())
            client = buildClient({"enabled": True, "key": "k"})
        self.assertTrue(client.enabled)
        client.close()


class TestStartup(UsageReportingTestCase):
    def setUp(self):
        super().setUp()
        self.requests = []
        self.arrived = threading.Event()
        self.server = stubServer(self.requests, self.arrived)
        self.addCleanup(self.server.shutdown)
        self.endpoint = "http://127.0.0.1:%d" % self.server.server_address[1]

    def test_startup_event_reaches_the_configured_endpoint(self):
        self.writeSettingsFile(
            {
                "usage_reporting": {
                    "enabled": True,
                    "endpoint": self.endpoint,
                    "key": "test-key",
                }
            }
        )

        client = startUsageReporting(self.settingsFile, self.log)
        self.addCleanup(client.close)

        self.assertTrue(self.arrived.wait(5), "the startup event never arrived")
        self.assertEqual(1, len(self.requests))
        request = self.requests[0]
        self.assertEqual("/api/metrics", request["path"])
        self.assertEqual("Bearer test-key", request["authorization"])
        self.assertEqual(
            {
                "application": "Kreatures",
                "name": "startup",
                "tags": {"version": readVersion(), "install": client.install_id},
            },
            request["body"],
        )
        with open(installIdFile(), "r") as f:
            self.assertEqual(client.install_id, f.readline().strip())
        self.assertEqual([], self.logged)

    def test_opted_out_sends_nothing(self):
        self.writeSettingsFile(
            {
                "usage_reporting": {
                    "enabled": False,
                    "endpoint": self.endpoint,
                    "key": "test-key",
                }
            }
        )

        client = startUsageReporting(self.settingsFile, self.log)

        self.assertFalse(client.enabled)
        self.assertFalse(self.arrived.wait(0.5))
        self.assertEqual([], self.requests)
        self.assertFalse(os.path.exists(installIdFile()))

    def test_do_not_track_sends_nothing_even_when_the_settings_say_on(self):
        self.writeSettingsFile(
            {
                "usage_reporting": {
                    "enabled": True,
                    "endpoint": self.endpoint,
                    "key": "test-key",
                }
            }
        )

        with mock.patch.dict(os.environ, {"DO_NOT_TRACK": "1"}):
            client = startUsageReporting(self.settingsFile, self.log)

        self.assertFalse(client.enabled)
        self.assertEqual("environment", client.disabled_reason)
        self.assertFalse(self.arrived.wait(0.5))
        self.assertEqual([], self.requests)
        self.assertEqual([], self.logged)
        self.assertFalse(os.path.exists(installIdFile()))

    def test_trace_usage_reporting_off_sends_nothing_on_a_first_run(self):
        original = usage_reporting.DEFAULT_ENDPOINT
        usage_reporting.DEFAULT_ENDPOINT = self.endpoint
        self.addCleanup(setattr, usage_reporting, "DEFAULT_ENDPOINT", original)

        with mock.patch.dict(os.environ, {"TRACE_USAGE_REPORTING": "off"}):
            client = startUsageReporting(self.settingsFile, self.log)

        self.assertFalse(client.enabled)
        self.assertEqual([], self.logged)
        self.assertFalse(os.path.exists(self.settingsFile))
        self.assertFalse(self.arrived.wait(0.5))
        self.assertEqual([], self.requests)

    def test_first_run_prints_the_notice_and_reports_to_the_default_endpoint(self):
        # The real default endpoint is production, so it is pointed at the
        # loopback stub for the duration of this test: nothing here may ever
        # reach trace.danielstephenson.dev.
        original = usage_reporting.DEFAULT_ENDPOINT
        usage_reporting.DEFAULT_ENDPOINT = self.endpoint
        self.addCleanup(setattr, usage_reporting, "DEFAULT_ENDPOINT", original)

        client = startUsageReporting(self.settingsFile, self.log)
        self.addCleanup(client.close)

        self.assertEqual([FIRST_RUN_NOTICE], self.logged)
        self.assertEqual(
            {"enabled": True, "endpoint": self.endpoint, "key": DEFAULT_KEY},
            self.readSettingsFile()["usage_reporting"],
        )
        self.assertTrue(self.arrived.wait(5), "the startup event never arrived")
        self.assertEqual("Bearer " + DEFAULT_KEY, self.requests[0]["authorization"])
        self.assertEqual("startup", self.requests[0]["body"]["name"])

        self.logged.clear()
        second = startUsageReporting(self.settingsFile, self.log)
        self.addCleanup(second.close)

        self.assertEqual(
            [], self.logged, "the notice must not be shown on the second run"
        )

    def test_never_raises_when_settings_loading_fails(self):
        def explode(*args, **kwargs):
            raise RuntimeError("boom")

        original = usage_reporting.loadSettings
        usage_reporting.loadSettings = explode
        self.addCleanup(setattr, usage_reporting, "loadSettings", original)

        client = startUsageReporting(self.settingsFile, self.log)

        self.assertFalse(client.enabled)


if __name__ == "__main__":
    unittest.main()
