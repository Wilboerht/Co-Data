from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from codata.processes import pid_alive, process_matches


class ProcessHelpersTests(unittest.TestCase):
    def test_pid_alive_for_current_process(self) -> None:
        self.assertTrue(pid_alive(os.getpid()))

    def test_pid_alive_for_unknown_process(self) -> None:
        self.assertFalse(pid_alive(999_999_999))

    def test_process_matches_requires_job_tokens(self) -> None:
        self.assertFalse(process_matches(os.getpid(), 1, 2))
        self.assertFalse(process_matches(None, 1, 2))
        self.assertFalse(process_matches(os.getpid(), None, 2))

    def test_process_matches_uses_token_boundaries(self) -> None:
        command = (
            "python -m codata.jobs --round-id 12 --job-id 20 --refresh-users"
        )
        with patch("codata.processes.process_command_line", return_value=command):
            self.assertTrue(process_matches(123, 12, 20))
            self.assertFalse(process_matches(123, 1, 20))
            self.assertFalse(process_matches(123, 12, 2))


if __name__ == "__main__":
    unittest.main()
