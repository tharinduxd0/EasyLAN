import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from easylan_app import main


class MainTests(unittest.TestCase):
    def test_gui_command_starts_the_application(self):
        with patch.object(sys, "argv", ["easylan.py"]):
            with patch("easylan_app.gui.App") as app:
                main.main()

        app.return_value.run.assert_called_once_with()

    def test_setup_command_uses_requested_data_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(sys, "argv", ["easylan.py", "--setup", "--data", temp_dir]):
                with patch.object(main, "setup_main", return_value="setup result") as setup:
                    self.assertEqual(main.main(), "setup result")

            setup.assert_called_once_with(Path(temp_dir))

    def test_restore_command_uses_requested_data_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(sys, "argv", ["easylan.py", "--restore", "--data", temp_dir]):
                with patch.object(main, "restore_main", return_value="restore result") as restore:
                    self.assertEqual(main.main(), "restore result")

            restore.assert_called_once_with(Path(temp_dir))


if __name__ == "__main__":
    unittest.main()
