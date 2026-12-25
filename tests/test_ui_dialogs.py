"""In-app UI helpers: file browser listing/filtering and the no-native-dialogs guard."""
import os
import tempfile
import unittest

import mpc_virtual_controller as m


class FileDialogHelperTests(unittest.TestCase):
    def test_glob_patterns(self):
        self.assertEqual(m._file_glob_patterns([("WAV audio", "*.wav"), ("All files", "*.*")]), ["*.wav"])
        self.assertEqual(m._file_glob_patterns([("Audio", "*.wav;*.mp3")]), ["*.wav", "*.mp3"])
        self.assertEqual(m._file_glob_patterns([("All", "*")]), [])
        self.assertEqual(m._file_glob_patterns(None), [])

    def test_file_list_sorts_and_filters(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "Zeta"))
            os.mkdir(os.path.join(d, "alpha"))
            for name in ("b.WAV", "a.wav", "c.txt", ".hidden"):
                with open(os.path.join(d, name), "w") as f:
                    f.write("x")
            dirs, files, err = m._file_list(d, ["*.wav"])
            self.assertEqual(err, "")
            self.assertEqual(dirs, ["alpha", "Zeta"])
            self.assertEqual(files, ["a.wav", "b.WAV"])
            dirs, files, err = m._file_list(d, None)
            self.assertEqual(files, ["a.wav", "b.WAV", "c.txt"])
            dirs, files, err = m._file_list(d, None, include_files=False)
            self.assertEqual(files, [])
            dirs, files, err = m._file_list(os.path.join(d, "missing"), None)
            self.assertEqual((dirs, files), ([], []))
            self.assertTrue(err)

    def test_places(self):
        places = m._file_places()
        labels = [p[0] for p in places]
        self.assertIn("Home", labels)
        self.assertTrue(all(os.path.isdir(p) for _, p in places))


class NoNativeDialogsTests(unittest.TestCase):
    def test_controller_uses_only_in_app_dialogs(self):
        with open(m.__file__, encoding="utf-8") as f:
            src = f.read()
        for token in ("messagebox.", "filedialog.", "colorchooser.", "simpledialog."):
            self.assertNotIn(token, src, token)
        # the only Toplevel left is the frameless card for pre-App/startup dialogs
        self.assertEqual(src.count("tk.Toplevel("), 1)
        self.assertIn("def _standalone_card", src)
        self.assertIn("def _ui_file_dialog", src)
        self.assertIn("def _ui_color_dialog", src)
        self.assertIn("def open_record_panel", src)


if __name__ == "__main__":
    unittest.main()
