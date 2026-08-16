from __future__ import annotations

import subprocess
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from seedance_video import auth
from seedance_video import cli
from seedance_video.errors import VideoRuntimeError


class DreaminaAuthTests(unittest.TestCase):
    @patch("seedance_video.auth.subprocess.run")
    @patch("seedance_video.auth._dreamina_binary", return_value="C:/bin/dreamina.exe")
    def test_status_uses_credit_command_as_login_probe(self, _binary, run) -> None:
        run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="{}", stderr="")
        with patch.dict(auth.CREDENTIALS, {}, clear=True):
            status = auth.auth_status()
        self.assertTrue(status["dreamina"]["configured"])
        self.assertEqual(run.call_args.args[0][1], "user_credit")

    @patch("seedance_video.auth.subprocess.run")
    @patch("seedance_video.auth._dreamina_binary", return_value="C:/bin/dreamina.exe")
    def test_headless_checklogin_closes_device_flow(self, _binary, run) -> None:
        run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        started = auth.dreamina_auth("login", headless=True)
        self.assertFalse(started["authorization_complete"])
        finished = auth.dreamina_checklogin("device-code", 45)
        self.assertTrue(finished["authorization_complete"])
        self.assertEqual(
            run.call_args.args[0],
            [
                "C:/bin/dreamina.exe",
                "login",
                "checklogin",
                "--device_code=device-code",
                "--poll=45",
            ],
        )

    def test_cli_entry_reports_runtime_error_without_click_traceback(self) -> None:
        stderr = StringIO()
        with (
            patch.object(cli, "app", side_effect=VideoRuntimeError("login expired")),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as raised,
        ):
            cli.app_entry()
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(stderr.getvalue().strip(), '{"error": "login expired"}')


if __name__ == "__main__":
    unittest.main()
