import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_bridge import ManagedGatewayFixture, complete, load_bridge, result


@unittest.skipUnless(sys.platform == "linux", "managed attach uses Linux peer credentials")
class VoicePolicyTest(ManagedGatewayFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.b.NATIVE_MANAGED = self.b.CLI_FALLBACK = True
        self.hermes.explicit_attachments = True
        self.hermes.scripts = [[(0, complete("unsafe fixture accepted the prompt"))]]
        self.hermes.config = {"profile": {"home": self.env["HERMES_HOME"]},
                              "full": {"config": {"approvals": {"mode": "manual", "single_query_mode": "deny"}}},
                              "approvals.mode": {"value": "manual"}}
        self.connect()

    def assert_refused(self, reason, keys):
        self.hermes.calls.clear()
        self.b._write_sid("existing")
        answer = self.b.ask_hermes("添付を見て", emit=self.events.append, photo="anBn")
        self.assertEqual(self.hermes.calls, [("config.get", {"key": key}) for key in keys])
        self.assertEqual(answer, "音声では承認の安全を確認できないため、依頼を送っていません。チャットからお願いします。")
        self.assertIn(reason, self.logs[-1])
        self.assertEqual(self.b._read_sid(), "existing")
        self.assertFalse(self.b._DEADLINE_FILE.exists())

    def test_refuses_finite_auto_approve_in_the_attached_profile(self):
        # Ambient profile/file/env changes cannot substitute for the connected owner.
        path = Path(self.env["HERMES_HOME"]) / "not-the-owner.yaml"
        path.write_text("approvals: {mode: manual, single_query_mode: deny}\n", encoding="utf-8")
        self.hermes.config["full"]["config"]["approvals"]["single_query_mode"] = "approve"
        with mock.patch.dict(os.environ, {"HOME": str(path.parent), "HERMES_HOME": str(path.parent / "wrong-home"),
                                          "HERMES_CONFIG": str(path), "HERMES_CONFIG_PATH": str(path),
                                          "HERMES_YOLO_MODE": "0"}):
            self.assert_refused("single-query policy is not deny", ["profile", "full"])

    def test_refuses_when_live_mode_is_off_despite_manual_snapshot(self):
        self.hermes.config["approvals.mode"] = {"value": "off"}
        self.assert_refused("live approval mode is not manual", ["profile", "full", "approvals.mode"])

    def test_manual_snapshot_without_execution_fence_is_not_a_permit(self):
        # Manual + deny is the safe snapshot, not an execution guarantee after a live edit or queue delay.
        self.assert_refused("no admission-scoped approval fence", ["profile", "full", "approvals.mode"])

    def test_refuses_unknown_settings_instead_of_treating_them_as_deny(self):
        self.hermes.config["full"]["config"]["approvals"]["single_query_mode"] = "${MODE}"
        self.assert_refused("single-query policy is not deny", ["profile", "full"])

    def test_refuses_config_from_another_profile(self):
        self.hermes.config["profile"] = {"home": self.env["HERMES_HOME"] + "-other"}
        self.assert_refused("could not verify Gateway profile approval settings", ["profile"])

    def test_refuses_unavailable_profile_config(self):
        self.hermes.refuse["config.get"] = "fixture breaking config read"
        self.assert_refused("could not verify Gateway profile approval settings", ["profile"])
        self.assertNotIn("fixture breaking config read", str(self.logs))


class VoiceFallbackTest(unittest.TestCase):
    def test_legacy_cli_cannot_provide_an_admission_fence(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {}, clear=True):
            bridge = load_bridge(folder)
            bridge._write_sid("existing")
            event = json.dumps(result("fixture CLI accepted the prompt"))
            outcome = mock.Mock(stdout=event, stderr="", returncode=0)
            process = mock.Mock(stdout=io.BytesIO(event.encode()), stderr=io.BytesIO(), returncode=0)
            with mock.patch.object(bridge.subprocess, "Popen", return_value=process) as popen, \
                    mock.patch.object(bridge.subprocess, "run", return_value=outcome) as run:
                for emit in (None, lambda _: None):
                    with self.subTest(streaming=emit is not None):
                        answer = bridge.ask_hermes("調べて", emit=emit)
                        self.assertIn("依頼を送っていません", answer)
                popen.assert_not_called()
                run.assert_not_called()
            self.assertEqual(bridge._read_sid(), "existing")
