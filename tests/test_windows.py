import tempfile
import unittest
from pathlib import Path

from easylan_app.core import Config
from easylan_app.windows import managed_share_items, share_name


class WindowsSharingTests(unittest.TestCase):
    def test_share_name_is_safe_and_bounded(self):
        self.assertEqual(share_name(r"C:\Users\Me\My Files"), "EasyLAN-My Files")
        self.assertEqual(share_name(r"C:\Users\Me\Folder:<>"), "EasyLAN-Folder___")

    def test_managed_shares_include_configured_folders(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "config"
            shared_dir = Path(temp_dir) / "shared"
            data_dir.mkdir()
            shared_dir.mkdir()
            cfg = Config(data_dir)
            cfg.shared = [str(shared_dir)]
            cfg.full_access = False

            items = managed_share_items(cfg)

            self.assertEqual(items, [{"name": "EasyLAN-shared", "path": str(shared_dir)}])


if __name__ == "__main__":
    unittest.main()
