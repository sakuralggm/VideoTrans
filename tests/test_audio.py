"""Audio extraction and offline upload lifecycle checks; never calls the cloud."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import app
import audio_extract
from test_app import FakeClient, Response, write_mp4


class AudioWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.video = self.root / "课程.mp4"
        write_mp4(self.video)
        self.client = FakeClient("test-audio-key")
        self.manager = app.Manager(self.root / "data", client_factory=lambda key: self.client, start_worker=False)
        self.manager.set_key("test-audio-key")
        self.audio_bytes = b"copied-original-audio-packets"

    def tearDown(self):
        self.temp.cleanup()

    def prepare(self, video, directory, source_sha256, check, progress):
        check()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "audio.m4a"
        path.write_bytes(self.audio_bytes)
        (directory / "audio.json").write_text("{}")
        progress(100)
        return dict(path=path, size=len(self.audio_bytes), codec="aac", offset_ms=500, reused=False)

    def upload(self, url, data, **kwargs):
        received = b""
        while chunk := data.read(8192):
            received += chunk
        self.assertEqual(received, self.audio_bytes)
        self.assertEqual(len(data), len(self.audio_bytes))
        return Response()

    def create(self):
        return self.manager.create({"video": str(self.video)})["id"]

    def run_offline(self, task_id):
        with patch.object(app, "extract_audio", side_effect=self.prepare), \
             patch.object(app.requests, "put", side_effect=self.upload), \
             patch.object(app.requests, "get", return_value=Response()):
            self.manager.run_task(task_id, self.manager.key)

    def test_audio_url_upload_size_cleanup_and_video_timeline(self):
        task_id = self.create()
        self.run_offline(task_id)
        task = self.manager.tasks[task_id]
        self.assertEqual(task["stage"], "completed", task.get("error"))
        self.assertEqual(task["size"], self.video.stat().st_size)
        self.assertEqual(task["upload_size"], len(self.audio_bytes))
        self.assertEqual(task["bytes_uploaded"], len(self.audio_bytes))
        body = next(kwargs["json"] for _, path, kwargs in self.client.calls if path.endswith("smart-transcribe"))
        self.assertIn("audio_url", body)
        self.assertNotIn("video_url", body)
        self.assertEqual(body["transcription_mode"], "asr_only")
        self.assertFalse((self.manager.data_dir / "audio-temp" / task_id).exists())
        self.assertTrue(self.video.exists())
        self.assertEqual(Path(task["output"]), self.video.with_suffix(".srt"))
        self.assertIn("00:00:00,500 --> 00:00:02,500", Path(task["output"]).read_text(encoding="utf-8-sig"))
        cached = self.manager.upload_cache.public(app.credential_scope(self.manager.key))[0]
        self.assertEqual(cached["sha256"], hashlib.sha256(self.audio_bytes).hexdigest())
        self.assertEqual(cached["name"], self.video.name)

    def test_failed_upload_keeps_audio_and_successful_retry_removes_it(self):
        task_id = self.create()
        failed = Response()
        failed.ok = False
        failed.status_code = 503
        with patch.object(app, "extract_audio", side_effect=self.prepare), patch.object(app.requests, "put", return_value=failed):
            self.manager.run_task(task_id, self.manager.key)
        self.assertEqual(self.manager.tasks[task_id]["stage"], "failed")
        self.assertTrue((self.manager.data_dir / "audio-temp" / task_id / "audio.m4a").exists())
        self.manager.resume(task_id)
        self.run_offline(task_id)
        self.assertEqual(self.manager.tasks[task_id]["stage"], "completed")
        self.assertFalse((self.manager.data_dir / "audio-temp" / task_id).exists())

    def test_submit_retry_reuses_uploaded_audio_without_extracting_again(self):
        task_id = self.create()
        original = self.client.call
        def call(method, path, **kwargs):
            if path.endswith("smart-transcribe"):
                raise app.TaskError("Simulated submit timeout")
            return original(method, path, **kwargs)
        with patch.object(self.client, "call", side_effect=call):
            self.run_offline(task_id)
        task = self.manager.tasks[task_id]
        self.assertEqual(task["stage"], "failed")
        self.assertEqual(task["upload_kind"], "audio")
        self.assertFalse((self.manager.data_dir / "audio-temp" / task_id).exists())
        self.manager.resume(task_id)
        with patch.object(app, "extract_audio", side_effect=AssertionError("must reuse file_id")), \
             patch.object(app.requests, "put", side_effect=AssertionError("must not upload")), \
             patch.object(app.requests, "get", return_value=Response()):
            self.manager.run_task(task_id, self.manager.key)
        self.assertEqual(task["stage"], "completed", task.get("error"))

    def test_identical_audio_from_different_videos_reuses_file_id(self):
        task_id = self.create()
        self.run_offline(task_id)
        other = self.root / "另一门课程.mp4"
        other.write_bytes(self.video.read_bytes() + b"different-video-content")
        other_id = self.manager.create({"video": str(other)})["id"]
        with patch.object(app, "extract_audio", side_effect=self.prepare), \
             patch.object(app.requests, "put", side_effect=AssertionError("audio should be cached")), \
             patch.object(app.requests, "get", return_value=Response()):
            self.manager.run_task(other_id, self.manager.key)
        task = self.manager.tasks[other_id]
        self.assertEqual(task["stage"], "completed", task.get("error"))
        self.assertTrue(task["cache_reused"])

    def test_unsupported_audio_falls_back_to_original_video(self):
        task_id = self.create()
        def upload(url, data, **kwargs):
            while data.read(8192):
                pass
            self.assertEqual(len(data), self.video.stat().st_size)
            return Response()
        with patch.object(app, "extract_audio", side_effect=audio_extract.AudioUnavailable("unsupported codec")), \
             patch.object(app.requests, "put", side_effect=upload), \
             patch.object(app.requests, "get", return_value=Response()):
            self.manager.run_task(task_id, self.manager.key)
        task = self.manager.tasks[task_id]
        self.assertEqual(task["stage"], "completed", task.get("error"))
        body = next(kwargs["json"] for _, path, kwargs in self.client.calls if path.endswith("smart-transcribe"))
        self.assertIn("video_url", body)
        self.assertNotIn("audio_url", body)
        self.assertEqual(task["audio_offset_ms"], 0)

    def test_paused_extraction_keeps_complete_local_audio(self):
        task_id = self.create()
        def paused(*args):
            self.prepare(*args)
            self.manager.events[task_id].set()
            raise app.Paused()
        with patch.object(app, "extract_audio", side_effect=paused), patch.object(app.requests, "put") as upload:
            self.manager.run_task(task_id, self.manager.key)
        self.assertEqual(self.manager.tasks[task_id]["stage"], "paused")
        upload.assert_not_called()
        self.assertTrue((self.manager.data_dir / "audio-temp" / task_id / "audio.m4a").exists())

    def test_old_saved_task_without_audio_option_still_uploads_video(self):
        task_id = self.create()
        self.manager.tasks[task_id].pop("extract_audio")
        self.manager.save()
        self.manager = app.Manager(self.root / "data", client_factory=lambda key: self.client, start_worker=False)
        self.manager.set_key("test-audio-key")
        self.manager.resume(task_id)
        def upload(url, data, **kwargs):
            self.assertEqual(len(data), self.video.stat().st_size)
            while data.read(8192):
                pass
            return Response()
        with patch.object(app, "extract_audio", side_effect=AssertionError("old task must stay on video")), \
             patch.object(app.requests, "put", side_effect=upload), \
             patch.object(app.requests, "get", return_value=Response()):
            self.manager.run_task(task_id, self.manager.key)
        self.assertEqual(self.manager.tasks[task_id]["stage"], "completed")
        body = next(kwargs["json"] for _, path, kwargs in self.client.calls if path.endswith("smart-transcribe"))
        self.assertIn("video_url", body)

    def test_failed_key_change_does_not_relabel_an_old_upload_as_the_new_key(self):
        task_id = self.create()
        original = self.client.call
        def submit_timeout(method, path, **kwargs):
            if path.endswith("smart-transcribe"):
                raise app.TaskError("Simulated submit timeout")
            return original(method, path, **kwargs)
        with patch.object(self.client, "call", side_effect=submit_timeout):
            self.run_offline(task_id)
        old_scope = self.manager.tasks[task_id]["credential_scope"]
        self.manager.set_key("another-test-audio-key")
        self.manager.resume(task_id)
        with patch.object(self.client, "call", side_effect=app.ApiFailure("AccessDenied")):
            self.run_offline(task_id)
        self.assertEqual(self.manager.tasks[task_id]["credential_scope"], old_scope)
        self.manager.resume(task_id)
        with patch.object(app, "extract_audio", side_effect=self.prepare), \
             patch.object(app.requests, "put", side_effect=self.upload) as upload, \
             patch.object(app.requests, "get", return_value=Response()):
            self.manager.run_task(task_id, self.manager.key)
        self.assertEqual(upload.call_count, 1)
        self.assertEqual(self.manager.tasks[task_id]["stage"], "completed")
        self.assertEqual(self.manager.tasks[task_id]["credential_scope"], app.credential_scope(self.manager.key))


class RealStreamCopyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.ffmpeg, cls.ffprobe = audio_extract.find_tools()
        except audio_extract.AudioUnavailable:
            raise unittest.SkipTest("FFmpeg not installed")
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.video = cls.root / "音轨测试.mp4"
        subprocess.run([str(cls.ffmpeg), "-v", "error", "-nostdin", "-f", "lavfi", "-i",
            "testsrc=size=640x360:rate=12", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=32000",
            "-t", "3", "-c:v", "mpeg4", "-q:v", "4", "-c:a", "aac", "-b:a", "96k", str(cls.video)],
            capture_output=True, check=True, creationflags=audio_extract.FLAGS)
        cls.digest = hashlib.sha256(cls.video.read_bytes()).hexdigest()

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def extract(self, folder, check=lambda: None):
        return audio_extract.extract_audio(self.video, self.root / folder, self.digest, check)

    def packet_hash(self, path):
        return subprocess.run([str(self.ffmpeg), "-v", "error", "-i", str(path), "-map", "0:a:0",
            "-c:a", "copy", "-f", "hash", "-hash", "sha256", "pipe:1"], capture_output=True,
            check=True, creationflags=audio_extract.FLAGS).stdout

    def test_original_encoded_packets_and_deterministic_extraction(self):
        first, second = self.extract("first"), self.extract("second")
        self.assertEqual(self.packet_hash(self.video), self.packet_hash(first["path"]))
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(first["codec"], "aac")
        self.assertEqual(first["offset_ms"], 0)

    def test_retry_reuses_complete_audio_and_detects_changed_temp_bytes(self):
        first = self.extract("retry")
        with patch.object(audio_extract, "find_tools", side_effect=AssertionError("must reuse local file")):
            reused = self.extract("retry")
        self.assertTrue(reused["reused"])
        data = first["path"].read_bytes()
        first["path"].write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        repaired = self.extract("retry")
        self.assertFalse(repaired["reused"])
        self.assertEqual(repaired["sha256"], first["sha256"])

    def test_cancellation_removes_partial_file(self):
        calls = [0]
        def check():
            calls[0] += 1
            if calls[0] >= 3:
                raise app.Paused()
        with self.assertRaises(app.Paused):
            self.extract("cancelled", check)
        self.assertFalse(list((self.root / "cancelled").glob("audio*")))

    def test_negative_offset_removes_cues_before_video_start(self):
        text = "1\n00:00:00,000 --> 00:00:00,500\n前置音频\n\n2\n00:00:02,000 --> 00:00:03,000\n有效音频\n"
        shifted = audio_extract.shift_srt(text, -1000)
        self.assertNotIn("前置音频", shifted)
        self.assertIn("1\n00:00:01,000 --> 00:00:02,000\n有效音频", shifted)

    def test_delayed_audio_retains_original_video_offset(self):
        video = self.root / "延迟音轨.mp4"
        subprocess.run([str(self.ffmpeg), "-v", "error", "-nostdin", "-f", "lavfi", "-i",
            "color=size=320x180:rate=10", "-itsoffset", "1", "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=32000", "-t", "3", "-c:v", "mpeg4", "-c:a", "aac", str(video)],
            capture_output=True, check=True, creationflags=audio_extract.FLAGS)
        result = audio_extract.extract_audio(video, self.root / "delayed", hashlib.sha256(video.read_bytes()).hexdigest(), lambda: None)
        self.assertGreater(result["offset_ms"], 900)
        self.assertLess(result["offset_ms"], 1100)
        self.assertEqual(self.packet_hash(video), self.packet_hash(result["path"]))
