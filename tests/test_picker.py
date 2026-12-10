"""Picker preferences use temporary data; no dialogs or production data."""
import json
from pathlib import Path
import tempfile
import unittest

from picker import initial_directory, remember_video_directory


class PickerPreferenceTests(unittest.TestCase):
    def test_remembers_selected_directory_across_calls_and_prefers_it_to_stale_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            old = base / "old"
            chosen = base / "中文 视频.课程"
            old.mkdir()
            chosen.mkdir()
            state = base / "data" / "picker-state.json"
            remember_video_directory([str(chosen / "第一课.mp4"), str(chosen / "第二课.mp4")], state)
            self.assertEqual(initial_directory("video", str(old / "old.mp4"), state), chosen)
            self.assertEqual(json.loads(state.read_text(encoding="utf-8")),
                             {"last_video_directory": str(chosen)})

    def test_cancel_preserves_last_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            state = base / "picker-state.json"
            remember_video_directory([str(base / "lesson.mp4")], state)
            saved = state.read_bytes()
            remember_video_directory([], state)
            self.assertEqual(state.read_bytes(), saved)

    def test_missing_saved_directory_falls_back_to_current_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            state = base / "picker-state.json"
            state.write_text(json.dumps({"last_video_directory": str(base / "removed")}), encoding="utf-8")
            self.assertEqual(initial_directory("video", str(base / "lesson.mp4"), state), base)

    def test_other_dialogs_keep_their_own_initial_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            videos = base / "videos"
            output = base / "subtitles.2026"
            videos.mkdir()
            output.mkdir()
            state = base / "picker-state.json"
            remember_video_directory([str(videos / "lesson.mp4")], state)
            self.assertEqual(initial_directory("output", str(output / "lesson.srt"), state), output)
            self.assertEqual(initial_directory("directory", str(output), state), output)

    def test_malformed_preferences_do_not_break_picker(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            state = base / "picker-state.json"
            for malformed in ("{", "[]", '{"last_video_directory":null}'):
                state.write_text(malformed, encoding="utf-8")
                self.assertEqual(initial_directory("video", str(base), state), base)

    def test_unwritable_preferences_do_not_lose_selection(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            blocker = base / "not-a-directory"
            blocker.write_text("x", encoding="utf-8")
            remember_video_directory([str(base / "lesson.mp4")], blocker / "picker-state.json")
            self.assertEqual(blocker.read_text(encoding="utf-8"), "x")


if __name__ == "__main__":
    unittest.main()
