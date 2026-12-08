"""Offline checks. No requests are sent to Volcengine."""
import io
import json
from pathlib import Path
import secrets
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from credentials import CredentialStore


def atom(kind, contents):
    return struct.pack(">I4s", len(contents) + 8, kind) + contents


def write_mp4(path):
    header = bytearray(32)
    struct.pack_into(">II", header, 12, 1000, 3000)
    path.write_bytes(atom(b"ftyp", b"isom\0\0\0\0") + atom(b"moov",
        atom(b"mvhd", bytes(header)) + atom(b"trak", atom(b"mdia", atom(b"hdlr", b"\0" * 8 + b"soun"))))
        + atom(b"mdat", b"x" * 32768))


class Response:
    ok = True
    status_code = 200
    content = "1\n00:00:00,000 --> 00:00:02,000\n文献综述写作。\n".encode("utf-8")


class FakeClient:
    def __init__(self, key):
        self.key = key
        self.calls = []
        self.failure = False

    def call(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if path.endswith("request-media-upload-url"):
            return {"result": {"method": "PUT", "upload_url": "https://upload.example.test/signed?secret=temporary",
                "upload_headers": [{"key": "x-upload-test", "value": "required"}], "file_id": "mediakit://test-file"}}
        if path.endswith("smart-transcribe"):
            return {"task_id": "cloud-test-task"}
        if self.failure:
            return {"status": "failed", "error": {"code": "SpeechPermissionDenied"}}
        return {"status": "completed", "result": {"subtitle_url": "https://download.example.test/result.srt?secret=temporary"}}

    def close(self):
        pass


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.video = self.root / "中文测试视频.mp4"
        write_mp4(self.video)
        self.client = FakeClient("private-test-key")
        self.manager = app.Manager(self.root / "data", client_factory=lambda key: self.client, start_worker=False)
        self.manager.set_key("private-test-key")

    def tearDown(self):
        self.temp.cleanup()

    def create(self):
        return self.manager.create({"video": str(self.video), "language": "zh-CN", "extract_audio": False})["id"]

    def upload(self, url, data, headers, **kwargs):
        self.assertNotIn("Authorization", headers)
        self.assertEqual(headers["x-upload-test"], "required")
        self.assertEqual(len(data), self.video.stat().st_size)
        stream = io.BytesIO()
        while chunk := data.read(8192):
            stream.write(chunk)
        self.assertEqual(stream.getvalue(), self.video.read_bytes())
        return Response()

    def test_full_workflow_saves_default_srt_and_separates_credentials(self):
        task_id = self.create()
        with patch.object(app.requests, "put", side_effect=self.upload), patch.object(app.requests, "get", return_value=Response()) as download:
            self.manager.run_task(task_id, "private-test-key")
        task = self.manager.tasks[task_id]
        self.assertEqual(task["stage"], "completed")
        self.assertEqual(Path(task["output"]), self.video.with_suffix(".srt"))
        self.assertIn("文献综述", Path(task["output"]).read_text(encoding="utf-8-sig"))
        self.assertNotIn("headers", download.call_args.kwargs)
        submitted = next(kwargs["json"] for method, path, kwargs in self.client.calls if path.endswith("smart-transcribe"))
        self.assertEqual(submitted["video_url"], "mediakit://test-file")
        self.assertEqual(submitted["output_format"], "srt")
        self.assertEqual(submitted["transcription_mode"], "asr_only")
        persisted = self.manager.state_path.read_text(encoding="utf-8")
        self.assertNotIn("private-test-key", persisted)
        self.assertNotIn("secret=temporary", persisted)
        self.assertNotIn("file_id", self.manager.snapshot()["tasks"][0])

    def test_resume_queries_existing_task_without_upload_or_submission(self):
        task_id = self.create()
        self.manager.update(task_id, task_id="existing-cloud-task", stage="paused")
        restarted = app.Manager(self.root / "data", client_factory=lambda key: self.client, start_worker=False)
        restarted.events[task_id] = threading.Event()
        with patch.object(app.requests, "put") as upload, patch.object(app.requests, "get", return_value=Response()):
            restarted.run_task(task_id, "private-test-key")
        upload.assert_not_called()
        self.assertEqual([call[0] for call in self.client.calls], ["GET"])
        self.assertIn("existing-cloud-task", self.client.calls[0][1])
        self.assertEqual(restarted.tasks[task_id]["stage"], "completed")

    def test_existing_subtitle_is_never_overwritten(self):
        self.video.with_suffix(".srt").write_text("已有字幕", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已.*存在"):
            self.create()
        self.assertEqual(self.video.with_suffix(".srt").read_text(encoding="utf-8"), "已有字幕")

    def test_paused_job_makes_no_network_calls(self):
        task_id = self.create()
        self.manager.pause(task_id)
        self.manager.run_task(task_id, "private-test-key")
        self.assertEqual(self.manager.tasks[task_id]["stage"], "paused")
        self.assertEqual(self.client.calls, [])

    def test_cloud_failure_is_recorded_and_not_retried_as_new_task(self):
        task_id = self.create()
        self.manager.update(task_id, task_id="cloud-failed", stage="recognizing")
        self.client.failure = True
        self.manager.run_task(task_id, "private-test-key")
        self.assertEqual(self.manager.tasks[task_id]["stage"], "failed")
        with self.assertRaisesRegex(ValueError, "云端任务已失败"):
            self.manager.resume(task_id)
        self.assertFalse(self.video.with_suffix(".srt").exists())

    def test_invalid_srt_is_not_written(self):
        task_id = self.create()
        self.manager.update(task_id, task_id="cloud-invalid", stage="recognizing")
        response = Response()
        response.content = b"<html>not subtitles</html>"
        with patch.object(app.requests, "get", return_value=response):
            self.manager.run_task(task_id, "private-test-key")
        self.assertEqual(self.manager.tasks[task_id]["stage"], "failed")
        self.assertFalse(self.video.with_suffix(".srt").exists())

    def test_duplicate_active_task_is_rejected(self):
        self.create()
        with self.assertRaisesRegex(ValueError, "已有进行中"):
            self.create()

    def test_ambiguous_submission_reuses_original_token_and_uploaded_file(self):
        task_id = self.create()
        original_call = self.client.call
        submissions = []
        def uncertain(method, path, **kwargs):
            if path.endswith("smart-transcribe"):
                submissions.append(kwargs["json"].copy())
                if len(submissions) == 1:
                    raise app.TaskError("模拟任务提交响应超时。")
            return original_call(method, path, **kwargs)
        self.client.call = uncertain
        with patch.object(app.requests, "put", side_effect=self.upload) as upload, patch.object(app.requests, "get", return_value=Response()):
            self.manager.run_task(task_id, "private-test-key")
            self.assertEqual(self.manager.tasks[task_id]["stage"], "failed")
            self.manager.resume(task_id)
            self.manager.run_task(task_id, "private-test-key")
        self.assertEqual(upload.call_count, 1)
        self.assertEqual(len(submissions), 2)
        self.assertEqual(submissions[0], submissions[1])
        self.assertEqual(self.manager.tasks[task_id]["stage"], "completed")


class LocalServerTests(unittest.TestCase):
    def test_local_api_requires_csrf_token_and_rejects_foreign_origins(self):
        with tempfile.TemporaryDirectory() as directory:
            server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
            server.manager = app.Manager(Path(directory), start_worker=False)
            server.token = secrets.token_urlsafe(32)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                initial = requests.get(base + "/api/bootstrap", timeout=2).json()
                self.assertEqual(initial["token"], server.token)
                response = requests.post(base + "/api/key", json={"api_key": "test-key"}, timeout=2)
                self.assertEqual(response.status_code, 403)
                headers = {"X-VideoTrans-Token": server.token}
                response = requests.post(base + "/api/key", headers=headers, json={"api_key": "test-key"}, timeout=2)
                self.assertEqual(response.status_code, 200)
                public = requests.get(base + "/api/tasks", timeout=2).text
                self.assertNotIn("test-key", public)
                headers["Origin"] = "https://foreign.example.test"
                response = requests.post(base + "/api/key", headers=headers, json={"api_key": "x"}, timeout=2)
                self.assertEqual(response.status_code, 403)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(2)


class ApiFailureTests(unittest.TestCase):
    def test_empty_output_is_not_misreported_as_a_permission_error(self):
        failure = app.ApiFailure("InvalidParameter", "trace-empty", path="/tools/smart-transcribe",
            message="process failed, status_code=6, message=output is empty", param="audio_url")
        self.assertIn("output is empty", str(failure))
        self.assertIn("未生成字幕", str(failure))
        self.assertNotIn("权限", str(failure))
        self.assertEqual(failure.param, "audio_url")

    def test_error_details_redact_credentials_and_signed_url_queries(self):
        message = app.safe_service_message("failed https://example.test/file?Signature=temporary-secret "
            "Bearer bearer-secret api_key=another-secret literal-secret", "literal-secret")
        for secret in ["temporary-secret", "bearer-secret", "another-secret", "literal-secret"]:
            self.assertNotIn(secret, message)
        self.assertIn("https://example.test/file", message)

    def test_cloud_failure_message_is_saved_for_the_user(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "课程.mp4"
            write_mp4(video)
            client = FakeClient("offline-diagnostic-key")
            original = client.call
            def call(method, path, **kwargs):
                if method == "GET":
                    return {"status":"failed", "request_id":"trace-empty", "error":{
                        "code":"InvalidParameter", "message":"output is empty", "param":"video_url"}}
                return original(method,path,**kwargs)
            client.call = call
            manager = app.Manager(root / "data",client_factory=lambda key:client,start_worker=False)
            manager.set_key("offline-diagnostic-key")
            task_id=manager.create({"video":str(video),"extract_audio":False})["id"]
            def upload(url,data,**kwargs):
                while data.read(8192):
                    pass
                return Response()
            with patch.object(app.requests,"put",side_effect=upload):
                manager.run_task(task_id,manager.key)
            task=manager.tasks[task_id]
            self.assertTrue(task["cloud_failed"])
            self.assertEqual(task["cloud_message"],"output is empty")
            self.assertEqual(task["error_stage"],"/tools/smart-transcribe")
            self.assertIn("output is empty",task["detail"])
            self.assertNotIn("权限",task["detail"])

    def test_rate_limit_retries_keep_same_idempotency_token(self):
        client = app.ApiClient("offline-test-credential")
        denied = requests.Response()
        denied.status_code = 429
        denied._content = b'{"success":false,"error":{"code":"RequestLimitExceeded"}}'
        accepted = requests.Response()
        accepted.status_code = 200
        accepted._content = b'{"success":true,"task_id":"accepted-on-retry"}'
        body = {"client_token":"stable-test-token", "video_url":"mediakit://test"}
        with patch.object(app.REQUEST_PACER, "wait"), patch.object(app.time, "sleep"), patch.object(client.session, "request", side_effect=[denied, accepted]) as request:
            result = client.call("POST", "/tools/smart-transcribe", json=body)
        client.close()
        self.assertEqual(result["task_id"], "accepted-on-retry")
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[0].kwargs["json"], request.call_args_list[1].kwargs["json"])
    def test_upload_denial_points_to_mediakit_key_not_speech_authorization(self):
        failure = app.ApiFailure("AccessDenied", "trace-test-001",
                                 path="/tools-sync/request-media-upload-url", http_status=403)
        self.assertIn("视频尚未上传", str(failure))
        self.assertIn("不要填写豆包语音控制台的 Key", str(failure))
        self.assertNotIn("跨服务授权", str(failure))
        self.assertIn("trace-test-001", str(failure))

    def test_top_level_error_contract_keeps_code_and_trace_id(self):
        client = app.ApiClient("offline-test-credential")
        response = requests.Response()
        response.status_code = 403
        response._content = json.dumps({"code":"AccessDenied", "request_id":"trace-top-level"}).encode()
        with patch.object(client.session, "request", return_value=response):
            with self.assertRaises(app.ApiFailure) as caught:
                client.call("POST", "/tools-sync/request-media-upload-url", json={})
        client.close()
        self.assertEqual(caught.exception.code, "AccessDenied")
        self.assertEqual(caught.exception.request_id, "trace-top-level")
        self.assertEqual(caught.exception.http_status, 403)


@unittest.skipUnless(app.os.name == "nt", "Windows DPAPI only")
class CredentialTests(unittest.TestCase):
    def test_remember_uses_encryption_and_restores_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = app.Manager(Path(directory), start_worker=False)
            manager.set_key("offline-test-credential", remember=True)
            encrypted = manager.credential_store.path.read_bytes()
            self.assertNotIn(b"offline-test-credential", encrypted)
            restarted = app.Manager(Path(directory), start_worker=False)
            self.assertTrue(restarted.snapshot()["key_configured"])
            self.assertTrue(restarted.snapshot()["key_remembered"])
            self.assertEqual(restarted.key, "offline-test-credential")
            self.assertNotIn("offline-test-credential", json.dumps(restarted.snapshot()))
            restarted.set_key(restarted.key, remember=False)
            self.assertFalse(restarted.credential_store.exists())
            self.assertTrue(restarted.snapshot()["key_configured"])

    def test_forget_removes_encrypted_credential(self):
        with tempfile.TemporaryDirectory() as directory:
            store = CredentialStore(Path(directory) / "credential.dpapi")
            store.save("offline-test-credential")
            store.clear()
            self.assertFalse(store.exists())


class BatchSchedulingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manager = app.Manager(self.root / "data", start_worker=False)
        self.manager.set_key("offline-test-credential")
        self.videos = []
        for index in range(3):
            folder=self.root / f"folder-{index}"
            folder.mkdir()
            video=folder / "课程.mp4"
            write_mp4(video)
            self.videos.append(str(video))

    def tearDown(self):
        self.manager.shutdown.set()
        self.manager.wake.set()
        self.temp.cleanup()

    def test_batch_defaults_to_each_videos_own_folder(self):
        result = self.manager.create_batch({"videos": self.videos})
        self.assertEqual(len(result["tasks"]), 3)
        self.assertFalse(result["skipped"])
        for task in result["tasks"]:
            self.assertEqual(task["output"], str(Path(task["video"]).with_suffix(".srt")))

    def test_unified_output_folder_rejects_same_name_collisions(self):
        destination=self.root / "subtitles"
        destination.mkdir()
        result=self.manager.create_batch({"videos":self.videos, "output_dir":str(destination)})
        self.assertEqual(len(result["tasks"]),1)
        self.assertEqual(len(result["skipped"]),2)
        self.assertEqual(Path(result["tasks"][0]["output"]).parent,destination)

    def test_batch_ids_separate_submissions_and_survive_restart(self):
        first=self.manager.create_batch({"videos":self.videos[:2]})
        second=self.manager.create_batch({"videos":self.videos[2:]})
        self.assertNotEqual(first["batch_id"],second["batch_id"])
        self.assertTrue(all(task["batch_id"]==first["batch_id"] for task in first["tasks"]))
        self.assertEqual(second["tasks"][0]["batch_id"],second["batch_id"])
        restarted=app.Manager(self.root / "data",start_worker=False)
        self.assertEqual(restarted.tasks[first["tasks"][0]["id"]]["batch_id"],first["batch_id"])

    def test_supplied_batch_id_is_used_and_invalid_id_rejected(self):
        batch_id="12345678123456781234567812345678"
        result=self.manager.create_batch({"videos":self.videos[:2],"batch_id":batch_id})
        self.assertTrue(all(task["batch_id"]==batch_id for task in result["tasks"]))
        single=self.manager.create({"video":self.videos[2],"batch_id":batch_id})
        self.assertEqual(single["batch_id"],batch_id)
        with self.assertRaisesRegex(ValueError,"批次"):
            self.manager.create_batch({"videos":self.videos,"batch_id":"invalid"})

    def test_existing_subtitle_is_skipped_without_reprocessing(self):
        Path(self.videos[0]).with_suffix(".srt").write_text("已有字幕",encoding="utf-8")
        result=self.manager.create_batch({"videos":self.videos})
        self.assertEqual(len(result["tasks"]),2)
        self.assertEqual(len(result["skipped"]),1)
        self.assertIn("已经存在",result["skipped"][0]["reason"])

    def test_scheduler_respects_parallelism_and_processes_remaining_queue(self):
        self.manager.set_parallelism(2)
        self.manager.create_batch({"videos":self.videos})
        release=threading.Event()
        first_pair=threading.Event()
        all_started=threading.Event()
        finished=threading.Event()
        lock=threading.Lock()
        started,completed=[],[]
        running=[0,0]
        def job(task_id,key):
            with lock:
                running[0]+=1; running[1]=max(running)
                started.append(task_id)
                if len(started)==2: first_pair.set()
                if len(started)==3: all_started.set()
            release.wait(3)
            self.manager.update(task_id,stage="completed")
            with lock:
                running[0]-=1
                completed.append(task_id)
                if len(completed)==3: finished.set()
        self.manager.run_task=job
        thread=threading.Thread(target=self.manager.worker,daemon=True)
        thread.start();self.manager.wake.set()
        try:
            self.assertTrue(first_pair.wait(2))
            self.assertEqual(len(started),2)
            self.assertFalse(all_started.is_set())
            release.set()
            self.assertTrue(finished.wait(3))
            self.assertEqual(running[1],2)
        finally:
            release.set();self.manager.shutdown.set();self.manager.wake.set();thread.join(2)

    def test_paused_cloud_job_reserves_slot_until_resumed_and_queried(self):
        original=self.manager.create({"video":self.videos[0]})["id"]
        self.manager.update(original,task_id="existing-cloud",stage="paused")
        other=self.manager.create({"video":self.videos[1]})["id"]
        other_started=threading.Event()
        def job(task_id,key):
            self.manager.update(task_id,stage="completed",cloud_finished=True)
            if task_id==other: other_started.set()
        self.manager.run_task=job
        thread=threading.Thread(target=self.manager.worker,daemon=True)
        thread.start();self.manager.wake.set()
        try:
            self.assertFalse(other_started.wait(.1))
            self.manager.resume(original)
            self.assertTrue(other_started.wait(2))
        finally:
            self.manager.shutdown.set();self.manager.wake.set();thread.join(2)


class UploadCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.video=self.root / "original.mp4"
        write_mp4(self.video)
        self.key="private-cache-test-key"
        self.manager=app.Manager(self.root / "data",client_factory=FakeClient,start_worker=False)
        self.manager.set_key(self.key)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def upload(url,data,**kwargs):
        while data.read(8192):
            pass
        return Response()

    def execute(self,video=None,**options):
        task_id=self.manager.create({"video":str(video or self.video),"extract_audio":False,**options})["id"]
        self.manager.run_task(task_id,self.key)
        task=self.manager.tasks[task_id]
        self.assertEqual(task["stage"],"completed",task.get("error"))
        return task

    def test_identical_bytes_at_different_paths_reuse_after_restart(self):
        renamed=self.root / "renamed.mp4"
        renamed.write_bytes(self.video.read_bytes())
        with patch.object(app.requests,"put",side_effect=self.upload) as upload, patch.object(app.requests,"get",return_value=Response()):
            first=self.execute()
            self.manager=app.Manager(self.root / "data",client_factory=FakeClient,start_worker=False)
            self.manager.set_key(self.key)
            second=self.execute(renamed)
        self.assertEqual(upload.call_count,1)
        self.assertTrue(second["cache_reused"])
        self.assertEqual(first["content_sha256"],second["content_sha256"])
        self.assertEqual(first["uploaded_at"],second["uploaded_at"])
        self.assertEqual(second["bytes_uploaded"],0)
        saved=self.manager.upload_cache.path.read_text(encoding="utf-8")
        self.assertNotIn(self.key,saved)
        self.assertNotIn("secret=temporary",saved)
        row=self.manager.upload_cache.public(app.credential_scope(self.key))[0]
        self.assertEqual(row["reuse_count"],1)
        self.assertNotIn("file_id",row)
        self.assertNotIn("credential_scope",self.manager.public(second))

    def test_same_path_size_and_mtime_but_changed_bytes_upload_again(self):
        with patch.object(app.requests,"put",side_effect=self.upload) as upload, patch.object(app.requests,"get",return_value=Response()):
            first=self.execute()
            Path(first["output"]).unlink()
            stat=self.video.stat()
            contents=self.video.read_bytes()
            self.video.write_bytes(contents[:-1]+b"y")
            app.os.utime(self.video,ns=(stat.st_atime_ns,stat.st_mtime_ns))
            second=self.execute()
        self.assertEqual(upload.call_count,2)
        self.assertNotEqual(first["content_sha256"],second["content_sha256"])
        self.assertFalse(second["cache_reused"])

    def test_expired_file_id_uploads_again(self):
        with patch.object(app.requests,"put",side_effect=self.upload) as upload, patch.object(app.requests,"get",return_value=Response()):
            first=self.execute()
            Path(first["output"]).unlink()
            self.manager.upload_cache.record(app.credential_scope(self.key),first["content_sha256"],first["file_id"],
                size=first["size"],name=first["name"],uploaded_at=time.time()-app.LIFETIME-1)
            self.execute()
        self.assertEqual(upload.call_count,2)

    def test_force_upload_bypasses_valid_cache(self):
        with patch.object(app.requests,"put",side_effect=self.upload) as upload, patch.object(app.requests,"get",return_value=Response()):
            first=self.execute()
            Path(first["output"]).unlink()
            self.execute(force_upload=True)
        self.assertEqual(upload.call_count,2)

    def test_different_credential_cannot_reuse_file_id(self):
        with patch.object(app.requests,"put",side_effect=self.upload) as upload, patch.object(app.requests,"get",return_value=Response()):
            first=self.execute()
            Path(first["output"]).unlink()
            self.key="another-offline-key"
            self.manager.set_key(self.key)
            self.assertEqual(self.manager.upload_cache.public(app.credential_scope(self.key)),[])
            self.execute()
        self.assertEqual(upload.call_count,2)

    def test_simultaneous_identical_files_upload_only_once(self):
        other=self.root / "same-content.mp4"
        other.write_bytes(self.video.read_bytes())
        ids=[self.manager.create({"video":str(video),"extract_audio":False})["id"] for video in (self.video,other)]
        entered,release=threading.Event(),threading.Event()
        def delayed_upload(*args,**kwargs):
            entered.set()
            release.wait(3)
            return self.upload(*args,**kwargs)
        threads=[threading.Thread(target=self.manager.run_task,args=(task_id,self.key)) for task_id in ids]
        with patch.object(app.requests,"put",side_effect=delayed_upload) as upload, patch.object(app.requests,"get",return_value=Response()):
            try:
                threads[0].start()
                self.assertTrue(entered.wait(2))
                threads[1].start()
                release.set()
            finally:
                release.set()
                for thread in threads:
                    if thread.ident: thread.join(4)
            self.assertEqual(upload.call_count,1)
        self.assertTrue(all(self.manager.tasks[task_id]["stage"]=="completed" for task_id in ids))
        self.assertEqual(sum(bool(self.manager.tasks[task_id].get("cache_reused")) for task_id in ids),1)

    def test_changed_bytes_while_uploading_are_not_submitted_or_cached(self):
        task_id=self.manager.create({"video":str(self.video),"extract_audio":False})["id"]
        client=FakeClient(self.key)
        self.manager.client_factory=lambda key:client
        def changed_upload(url,data,**kwargs):
            data.hasher.update(b"altered bytes")
            return self.upload(url,data,**kwargs)
        with patch.object(app.requests,"put",side_effect=changed_upload):
            self.manager.run_task(task_id,self.key)
        self.assertEqual(self.manager.tasks[task_id]["stage"],"failed")
        self.assertFalse(any(path.endswith("smart-transcribe") for _,path,_ in client.calls))
        self.assertEqual(self.manager.upload_cache.public(app.credential_scope(self.key)),[])


if __name__ == "__main__":
    unittest.main()
