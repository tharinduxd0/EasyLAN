import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from easylan_app.gui import App, Pane, drag_transfer_direction, local_drop_destination


class DragAndDropTests(unittest.TestCase):
    def test_dragging_from_local_to_remote_sends(self):
        self.assertEqual(drag_transfer_direction(False, True), "send")

    def test_dragging_from_remote_to_local_downloads(self):
        self.assertEqual(drag_transfer_direction(True, False), "get")

    def test_dropping_within_same_pane_does_not_transfer(self):
        self.assertIsNone(drag_transfer_direction(False, False))
        self.assertIsNone(drag_transfer_direction(True, True))

    def test_drop_on_local_folder_uses_that_folder(self):
        entry = {"name": "Documents", "dir": True}
        self.assertEqual(local_drop_destination(r"C:\Users\Me", entry),
                         os.path.join(r"C:\Users\Me", "Documents"))

    def test_drop_on_local_root_folder_uses_root_entry(self):
        self.assertEqual(local_drop_destination("", {"name": "D:\\", "dir": True}), "D:\\")

    def test_drop_on_local_file_or_empty_space_uses_current_directory(self):
        self.assertEqual(local_drop_destination(r"C:\Users\Me", {"name": "notes.txt", "dir": False}),
                         r"C:\Users\Me")
        self.assertEqual(local_drop_destination(r"C:\Users\Me", None), r"C:\Users\Me")

    def test_drag_release_sends_selected_local_items(self):
        app = object.__new__(App)
        app.root = Mock()
        source = object.__new__(Pane)
        source.remote, source.path = False, r"C:\Source"
        target = object.__new__(Pane)
        target.remote = True
        app.drag_state = {
            "pane": source,
            "active": True,
            "entries": [{"name": "one.txt"}, {"name": "two.txt"}],
        }
        app.widget_at = Mock(return_value=target)
        app.send = Mock()
        app.get = Mock()

        app.end_drag(SimpleNamespace(x_root=10, y_root=20))

        app.send.assert_called_once_with(paths=[
            os.path.join(r"C:\Source", "one.txt"),
            os.path.join(r"C:\Source", "two.txt"),
        ])
        app.get.assert_not_called()
        self.assertIsNone(app.drag_state)

    def test_drag_release_downloads_to_dropped_folder(self):
        app = object.__new__(App)
        app.root = Mock()
        source = object.__new__(Pane)
        source.remote, source.path = True, "Shared"
        target = object.__new__(Pane)
        target.remote, target.path = False, r"C:\Users\Me"
        target.tree = SimpleNamespace(
            identify_row=Mock(return_value="folder"),
            winfo_rooty=Mock(return_value=100),
        )
        target.entries = {"folder": {"name": "Documents", "dir": True}}
        items = [{"name": "remote.txt", "dir": False, "size": 20}]
        app.drag_state = {"pane": source, "active": True, "entries": items}
        app.widget_at = Mock(return_value=target)
        app.send = Mock()
        app.get = Mock()

        app.end_drag(SimpleNamespace(x_root=10, y_root=120))

        target.tree.identify_row.assert_called_once_with(20)
        app.get.assert_called_once_with(
            entries=items, dest_dir=os.path.join(r"C:\Users\Me", "Documents"))
        app.send.assert_not_called()

    def test_rapid_drag_release_without_motion_does_not_transfer(self):
        app = object.__new__(App)
        app.root = Mock()
        app.drag_state = {"active": False}
        app.widget_at = Mock()
        app.send = Mock()
        app.get = Mock()

        app.end_drag(SimpleNamespace(x_root=10, y_root=20))

        app.widget_at.assert_not_called()
        app.send.assert_not_called()
        app.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
