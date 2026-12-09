import json
import tempfile
import unittest
from pathlib import Path

from easylan_app.core import Config, fmt_size, safe_rel


class CoreTests(unittest.TestCase):
    def test_safe_rel_removes_traversal_and_normalizes_separators(self):
        self.assertEqual(safe_rel(r"..\folder/..\notes.txt"), "folder/notes.txt")

    def test_fmt_size_formats_bytes_and_kilobytes(self):
        self.assertEqual(fmt_size(12), "12 B")
        self.assertEqual(fmt_size(1536), "1.5 KB")

    def test_config_persists_settings_and_creates_shared_folder(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "config"
            shared_dir = Path(temp_dir) / "shared"
            data_dir.mkdir()
            (data_dir / "config.json").write_text(
                json.dumps({"shared": [str(shared_dir)]}),
                "utf-8",
            )
            config = Config(data_dir)
            config.code = "123456"
            config.save()

            restored = Config(data_dir)

            self.assertTrue(shared_dir.is_dir())
            self.assertEqual(restored.code, "123456")
            self.assertEqual(restored.shared, [str(shared_dir)])
            self.assertEqual(json.loads(restored.file.read_text("utf-8"))["code"], "123456")


if __name__ == "__main__":
    unittest.main()
