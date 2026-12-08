"""VideoTrans: localhost-only video transcription workspace."""
from __future__ import annotations

import argparse
import hashlib
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import random
import re
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urlsplit
import uuid
import webbrowser

import requests
from media import TaskError, inspect_video, validate_srt
from credentials import CredentialStore
from upload_cache import UploadCache, credential_scope, LIFETIME, EXPIRY_MARGIN
from audio_extract import AudioUnavailable, cleanup_audio, extract_audio, find_tools, shift_srt

ROOT = Path(__file__).resolve().parent
API = "https://mediakit.cn-beijing.volces.com/api/v1"
ACTIVE = {"queued", "hashing", "extracting", "preparing", "uploading", "submitting", "recognizing", "downloading"}
STAGES = {"queued": "排队中", "hashing": "校验文件内容", "preparing": "准备上传", "uploading": "上传视频",
          "extracting": "提取原音轨",
          "submitting": "提交识别", "recognizing": "云端识别", "downloading": "保存字幕",
          "completed": "已完成", "failed": "失败", "paused": "已暂停"}


class RequestPacer:
    """All app API clients share a conservative two-requests-per-second pace."""
    def __init__(self, interval=.5):
        self.interval = interval
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self, stop=None):
        with self.lock:
            now = time.monotonic()
            scheduled = max(now, self.next_at)
            self.next_at = scheduled + self.interval
        delay = max(0.0, scheduled - time.monotonic())
        if stop is not None:
            if stop.wait(delay):
                raise TaskError("本地请求已暂停。")
        elif delay:
            time.sleep(delay)


REQUEST_PACER = RequestPacer()


class Paused(Exception):
    pass


def safe_service_message(value, key=""):
    message=str(value or "")
    if key:
        message=message.replace(key,"[redacted]")
    def strip_query(match):
        parsed=urlsplit(match.group(0))
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    message=re.sub(r"https?://[^\s\"'<>]+",strip_query,message)
    message=re.sub(r"(?i)Bearer\s+[^\s\"'<>]+","Bearer [redacted]",message)
    message=re.sub(r"(?i)((?:api[_-]?key|access[_-]?token|secret[_-]?key|signature)\s*[=:]\s*)[^\s,;\"'<>]+",r"\1[redacted]",message)
    return message[:1000]


class ApiFailure(Exception):
    def __init__(self, code, request_id="", path="", http_status=None, message="", param=""):
        hints = {"AuthenticationFailed": "API Key 无效或已过期，请重新设置。",
                 "AuthenticationError": "API Key 缺失或无效，请使用 AI MediaKit 专用 API Key。",
                 "AccessDenied": "请检查 MediaKit 权限与豆包语音跨服务授权。",
                 "Unauthorized": "请检查 API Key 和服务权限。",
                 "MissingParameter": "请求缺少必要参数，请查看云端说明。",
                 "InvalidParameter": "输入参数或媒体处理条件不满足接口要求，请查看云端说明。",
                 "SpeechPermissionDenied": "豆包语音访问被拒绝，请检查服务开通及跨服务授权。"}
        self.code = str(code)
        self.request_id = request_id
        self.path = path
        self.http_status = http_status
        self.cloud_message = safe_service_message(message)
        self.param = safe_service_message(param)
        hint = hints.get(self.code, "云端处理未完成，请查看具体错误说明。")
        if "output is empty" in self.cloud_message.lower():
            hint = "云端处理输出为空，未生成字幕。可检查音轨或改用音频输入重试。"
        if path == "/tools-sync/request-media-upload-url" and (
            self.code in {"AccessDenied", "AuthenticationError", "AuthenticationFailed", "Unauthorized"}
            or http_status in {401, 403}
        ):
            hint = ("申请 MediaKit 上传地址被拒绝，视频尚未上传。请使用 AI MediaKit 控制台"
                    "“基础配置 → API Key 管理”创建的专用 Key，不要填写豆包语音控制台的 Key。"
                    "若已使用 MediaKit Key，请核查 MediaKit 服务状态及该 Key 的访问权限。")
        super().__init__(hint
                         + f" 错误码：{self.code}"
                         + (f"；云端说明：{self.cloud_message}" if self.cloud_message else "")
                         + (f"；参数：{self.param}" if self.param else "")
                         + (f"；请求 ID：{request_id}" if request_id else ""))


class ApiClient:
    def __init__(self, key):
        self.session = requests.Session()
        self.session.headers["Authorization"] = "Bearer " + key

    def call(self, method, path, **kwargs):
        for attempt in range(4):
            stop = getattr(self, "stop_event", None)
            REQUEST_PACER.wait(stop)
            try:
                response = self.session.request(method, API + path, timeout=(20, 90), **kwargs)
            except requests.RequestException as exc:
                raise TaskError(f"网络请求未完成（{type(exc).__name__}）。可继续原任务。") from None
            try:
                result = response.json()
            except ValueError:
                raise TaskError(f"服务未返回有效 JSON（HTTP {response.status_code}）。") from None
            if not isinstance(result, dict):
                raise TaskError("服务响应结构异常。")
            if response.ok and result.get("success") is True:
                return result
            nested = result.get("error") or {}
            code = nested.get("code") or result.get("code") or f"HTTP {response.status_code}"
            limited = response.status_code == 429 or code in {"RequestLimitExceeded", "Throttling", "TooManyRequests"}
            if limited and attempt < 3:
                delay = min(15, 2 ** attempt + random.uniform(.1, .5))
                try:
                    delay = min(30, max(delay, float(response.headers.get("Retry-After", "0"))))
                except ValueError:
                    pass
                if stop is not None:
                    if stop.wait(delay):
                        raise TaskError("本地请求已暂停。")
                else:
                    time.sleep(delay)
                continue
            request_id = (result.get("request_id") or result.get("requestId")
                          or response.headers.get("X-Tt-Logid") or response.headers.get("X-Request-Id", ""))
            message=nested.get("message") or result.get("message") or ""
            key=self.session.headers.get("Authorization","").removeprefix("Bearer ")
            raise ApiFailure(code, request_id, path=path, http_status=response.status_code,
                             message=safe_service_message(message,key),param=nested.get("param",""))

    def close(self):
        self.session.close()


class ProgressFile:
    def __init__(self, stream, size, callback, stop):
        self.stream, self.size, self.callback, self.stop = stream, size, callback, stop
        self.hasher = hashlib.sha256()

    def __len__(self):
        return self.size

    def tell(self):
        return self.stream.tell()

    def read(self, length=-1):
        if self.stop.is_set():
            raise Paused()
        chunk = self.stream.read(length)
        self.hasher.update(chunk)
        self.callback(self.stream.tell())
        return chunk


class Manager:
    def __init__(self, data_dir=ROOT / "data", client_factory=ApiClient, start_worker=True):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "tasks.json"
        self.lock = threading.RLock()
        self.tasks = {}
        self.pending = deque()
        self.running = set()
        self.parallelism = 1
        self.upload_cache = UploadCache(self.data_dir / "upload-cache.json")
        self.upload_locks = {}
        self.events = {}
        self.wake = threading.Event()
        self.shutdown = threading.Event()
        self.key = ""
        self.credential_store = CredentialStore(self.data_dir / "credentials.dpapi")
        self.credential_notice = ""
        if self.credential_store.exists():
            try:
                self.key = self.credential_store.load()
            except (OSError, UnicodeError):
                self.credential_notice = "已保存的凭证无法在当前 Windows 账户下读取，请重新输入。"
        self.client_factory = client_factory
        self.picker_lock = threading.Lock()
        if self.state_path.exists():
            try:
                saved = json.loads(self.state_path.read_text(encoding="utf-8"))
                self.tasks = {item["id"]: item for item in saved}
            except (OSError, ValueError, TypeError, KeyError):
                # Preserve invalid files for inspection; do not overwrite them silently.
                raise RuntimeError("data/tasks.json 无法读取，请保留该文件并检查后重新启动。")
            for task in self.tasks.values():
                if task["stage"] in ACTIVE:
                    task.update(stage="paused", detail="软件已重启。输入 API Key 后可继续。", rate=0)
        if start_worker:
            threading.Thread(target=self.worker, daemon=True, name="transcription-worker").start()

    def save(self):
        # Called under the RLock. Credentials and signed URLs are never part of task records.
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(list(self.tasks.values()), ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.state_path)

    def public(self, task):
        fields = {k: v for k, v in task.items() if k not in {"file_id", "client_token", "fingerprint", "credential_scope", "source_sha256"}}
        fields["stage_label"] = STAGES.get(task["stage"], task["stage"])
        if task["stage"] == "uploading" and task.get("upload_kind") == "audio":
            fields["stage_label"] = "上传音频"
        fields["output_exists"] = task["stage"] == "completed" and Path(task["output"]).is_file()
        return fields

    def snapshot(self):
        try:
            find_tools()
            audio_tools_available = True
        except AudioUnavailable:
            audio_tools_available = False
        with self.lock:
            return {"tasks": [self.public(t) for t in reversed(list(self.tasks.values()))],
                    "key_configured": bool(self.key), "key_remembered": self.credential_store.exists(),
                    "credential_notice": self.credential_notice, "server_time": time.time(),
                    "parallelism": self.parallelism, "local_running": len(self.running),
                    "audio_extraction_available": audio_tools_available,
                    "cloud_slots_reserved": sum(1 for t in self.tasks.values() if t.get("task_id")
                        and t["stage"] in {"paused", "failed"} and not t.get("cloud_failed") and not t.get("cloud_finished"))}

    def set_parallelism(self, value):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 20:
            raise ValueError("并发数须为 1 至 20 的整数，且不能超过豆包语音实际配额。")
        with self.lock:
            self.parallelism = value
            self.wake.set()

    def create_batch(self, body):
        videos = body.get("videos")
        if not isinstance(videos, list) or not 1 <= len(videos) <= 100:
            raise ValueError("每批请选择 1 至 100 个视频。")
        if not self.key:
            raise ValueError("请先输入 MediaKit API Key。")
        output_dir = body.get("output_dir", "")
        directory = Path(output_dir).expanduser().resolve() if output_dir else None
        if directory is not None and not directory.is_dir():
            raise ValueError("所选输出文件夹不存在。")
        created, skipped = [], []
        try:
            batch_id = uuid.UUID(str(body["batch_id"])).hex if body.get("batch_id") else uuid.uuid4().hex
        except (ValueError, TypeError, AttributeError):
            raise ValueError("提交批次标识无效，请刷新页面后重试。") from None
        batch_submitted_at = time.time()
        with self.lock:
            if "parallelism" in body:
                self.set_parallelism(body["parallelism"])
            for video in videos:
                try:
                    if not isinstance(video, str):
                        raise ValueError("视频路径无效。")
                    request = {"video": video, "language": body.get("language", "zh-CN"),
                               "extract_audio": body.get("extract_audio", True),
                               "speaker_info": bool(body.get("speaker_info")), "force_upload":bool(body.get("force_upload"))}
                    if directory:
                        request["output"] = str(directory / Path(video).with_suffix(".srt").name)
                    created.append(self.create(request, batch_id=batch_id, batch_submitted_at=batch_submitted_at))
                except (OSError, ValueError, TaskError) as exc:
                    skipped.append({"video": str(video), "reason": str(exc)})
        return {"tasks": created, "skipped": skipped, "batch_id": batch_id, "batch_submitted_at": batch_submitted_at}

    def update(self, local_id, **fields):
        with self.lock:
            task = self.tasks[local_id]
            task.update(fields, updated_at=time.time())
            self.save()

    def log(self, task_id, text, level="info"):
        with self.lock:
            task = self.tasks[task_id]
            task.setdefault("logs", []).append({"time": time.time(), "text": text, "level": level})
            task["logs"] = task["logs"][-100:]
            self.save()

    def set_key(self, key, remember=False):
        key = str(key).strip()
        if not key or len(key) > 8192 or any(c in key for c in "\r\n"):
            raise ValueError("请输入有效的 MediaKit API Key。")
        with self.lock:
            if remember:
                self.credential_store.save(key)
            else:
                self.credential_store.clear()
            self.key = key
            self.credential_notice = ""

    def create(self, body, *, batch_id=None, batch_submitted_at=None):
        if body.get("api_key"):
            self.set_key(body["api_key"])
        if not self.key:
            raise ValueError("请先输入 MediaKit API Key。")
        try:
            batch_id = batch_id or (uuid.UUID(str(body["batch_id"])).hex if body.get("batch_id") else uuid.uuid4().hex)
        except (ValueError, TypeError, AttributeError):
            raise ValueError("提交批次标识无效，请刷新页面后重试。") from None
        batch_submitted_at = time.time() if batch_submitted_at is None else batch_submitted_at
        video = Path(str(body.get("video", ""))).expanduser().resolve(strict=True)
        if not video.is_file() or video.suffix.lower() not in {".mp4", ".mov", ".m4v"}:
            raise ValueError("请选择 MP4、MOV 或 M4V 视频文件。")
        info = inspect_video(video)
        output = Path(str(body.get("output") or video.with_suffix(".srt"))).expanduser().resolve()
        if output.suffix.lower() != ".srt":
            raise ValueError("字幕文件后缀必须是 .srt。")
        if output.exists():
            raise ValueError("输出文件已经存在，请换一个文件名。已有字幕不会被覆盖。")
        if not output.parent.is_dir():
            raise ValueError("输出文件夹不存在，请重新选择保存位置。")
        language = body.get("language", "zh-CN")
        if language not in {"zh-CN", "en-US", "ja-JP", "yue-CN", "auto"}:
            raise ValueError("请选择界面提供的识别语种。")
        stat = video.stat()
        fingerprint = [str(video), stat.st_size, stat.st_mtime_ns]
        with self.lock:
            for old in self.tasks.values():
                if old["stage"] in ACTIVE and (old["video"] == str(video) or old["output"] == str(output)):
                    raise ValueError("此视频或输出位置已有进行中的任务，请查看任务记录。")
            task_id = uuid.uuid4().hex
            self.tasks[task_id] = {
                "id": task_id, "video": str(video), "name": video.name, "output": str(output),
                "batch_id": batch_id, "batch_submitted_at": batch_submitted_at,
                "fingerprint": fingerprint, "language": language, "speaker_info": bool(body.get("speaker_info")),
                "force_upload":bool(body.get("force_upload")),
                "extract_audio": bool(body.get("extract_audio", True)), "upload_kind": "video",
                "size": info["size_bytes"], "duration": info["duration_seconds"], "stage": "queued",
                "detail": "等待可用并发槽位后开始。", "bytes_uploaded": 0, "rate": 0,
                "created_at": time.time(), "updated_at": time.time(), "client_token": uuid.uuid4().hex,
                "logs": [], "cue_count": 0}
            self.events[task_id] = threading.Event()
            self.pending.append(task_id)
            self.save()
            self.wake.set()
            return self.public(self.tasks[task_id])

    def pause(self, task_id):
        with self.lock:
            task = self.tasks[task_id]
            if task["stage"] not in ACTIVE:
                raise ValueError("此任务当前没有在运行。")
            self.events.setdefault(task_id, threading.Event()).set()
            self.update(task_id, stage="paused", detail="已停止本地处理；已提交的云端任务会继续运行。", rate=0)
            self.log(task_id, "已暂停本地处理。恢复时优先查询原云端任务。")

    def resume(self, task_id):
        with self.lock:
            task = self.tasks[task_id]
            if task["stage"] not in {"paused", "failed"}:
                raise ValueError("仅暂停或失败的任务可以继续。")
            if not self.key:
                raise ValueError("请先设置本次运行使用的 API Key。")
            if task.get("cloud_failed"):
                raise ValueError("此云端任务已失败。请解决权限或文件问题后，新建识别任务。")
            # Do not clear a stop event while its worker is still unwinding.
            if task_id in self.running:
                raise ValueError("正在停止本地请求，请稍候几秒再继续。")
            self.events[task_id] = threading.Event()
            self.update(task_id, stage="queued", detail="等待继续原任务。", error="")
            # Resuming an accepted cloud job can release a reserved slot after querying it.
            self.pending.appendleft(task_id)
            self.wake.set()

    def worker(self):
        while not self.shutdown.is_set():
            self.wake.wait(.5)
            with self.lock:
                self.wake.clear()
                while self.pending and len(self.running) < self.parallelism:
                    task_id = self.pending[0]
                    task = self.tasks[task_id]
                    if task["stage"] != "queued":
                        self.pending.popleft()
                        continue
                    # Paused cloud jobs continue on the server. Do not schedule new work
                    # over their reserved slots; a resume/query is still allowed.
                    reserved = sum(1 for t in self.tasks.values() if t.get("task_id")
                        and t["stage"] in {"paused", "failed"} and not t.get("cloud_failed") and not t.get("cloud_finished"))
                    if not task.get("task_id") and len(self.running) + reserved >= self.parallelism:
                        if task["detail"] != "有暂停的云端任务仍占用并发，请先继续查询原任务。":
                            self.update(task_id, detail="有暂停的云端任务仍占用并发，请先继续查询原任务。")
                        break
                    self.pending.popleft()
                    self.running.add(task_id)
                    threading.Thread(target=self.execute, args=(task_id, self.key), daemon=True,
                                     name=f"transcribe-{task_id[:8]}").start()

    def execute(self, task_id, key):
        try:
            self.run_task(task_id, key)
        finally:
            with self.lock:
                self.running.discard(task_id)
                self.wake.set()

    def prepare_audio_input(self, task_id, task, check):
        video = Path(task["video"])
        if not task.get("extract_audio"):
            return video
        self.update(task_id, stage="hashing", detail="校验原视频内容，准备提取原音轨。", hash_bytes=0, hash_size=task["size"])
        hasher, hashed, last = hashlib.sha256(), 0, 0.0
        with video.open("rb") as source:
            while chunk := source.read(4 * 1024 * 1024):
                check(); hasher.update(chunk); hashed += len(chunk)
                now = time.monotonic()
                if now-last > .3 or hashed == task["size"]:
                    self.update(task_id, hash_bytes=hashed)
                    last = now
        source_digest = hasher.hexdigest()
        stat = video.stat()
        if [str(video),stat.st_size,stat.st_mtime_ns] != task["fingerprint"]:
            raise TaskError("原视频在提取前发生变化，请重新选择视频。")
        if task.get("source_sha256") and task["source_sha256"] != source_digest:
            raise TaskError("原视频内容与此任务不一致，请新建任务。")
        self.update(task_id, source_sha256=source_digest, stage="extracting", extract_progress=0,
                    detail="在本机直接提取原音轨，不重新编码。")
        last_progress = [0.0]
        def progress(value):
            check()
            now = time.monotonic()
            if now-last_progress[0] > .3 or value == 100:
                self.update(task_id, extract_progress=value)
                last_progress[0] = now
        try:
            audio = extract_audio(video, self.data_dir / "audio-temp" / task_id, source_digest, check, progress)
        except AudioUnavailable as error:
            check()
            fields = dict(upload_kind="video", upload_size=task["size"], audio_offset_ms=0)
            self.update(task_id, **fields); task.update(fields)
            self.log(task_id, str(error), "warning")
            return video
        stat = video.stat()
        if [str(video),stat.st_size,stat.st_mtime_ns] != task["fingerprint"]:
            raise TaskError("原视频在提取期间发生变化，请重新选择视频。")
        fields = dict(upload_kind="audio", upload_size=audio["size"], audio_codec=audio["codec"],
                      audio_offset_ms=audio["offset_ms"], source_sha256=source_digest)
        self.update(task_id, **fields); task.update(fields)
        saved = (1-audio["size"]/task["size"])*100
        comparison = f"上传量减少 {saved:.1f}%" if saved >= 0 else "音轨大小与原视频相近"
        self.log(task_id, f"{'复用本机临时音轨' if audio['reused'] else '原音轨提取完成'}："
                 f"{audio['codec']}，{audio['size']/1024**2:.2f} MiB；原视频 {task['size']/1024**2:.2f} MiB，{comparison}。")
        return audio["path"]

    def clear_audio(self, task_id):
        try:
            # task_id is generated by this app. Never delete paths read from task data.
            if uuid.UUID(task_id).hex != task_id:
                return
            cleanup_audio(self.data_dir / "audio-temp" / task_id)
        except (OSError, ValueError):
            self.log(task_id, "临时音轨暂未清理，将在继续任务时再次尝试；不影响云端识别。", "warning")

    def ensure_upload(self, task_id, task, key, client, stop, check, payload=None):
        video=Path(task["video"])
        payload=Path(payload) if payload is not None else video
        upload_stat=payload.stat()
        upload_fingerprint=[upload_stat.st_size,upload_stat.st_mtime_ns]
        upload_size=upload_stat.st_size
        self.update(task_id, upload_size=upload_size)
        task["upload_size"]=upload_size
        media_label="音频" if task.get("upload_kind")=="audio" else "视频"
        scope=credential_scope(key)
        # Old versions did not compute content hashes. Keep same-task recovery,
        # but never invent a checksum or globally index an unverified old upload.
        if task.get("file_id") and not task.get("content_sha256") and time.time()-task.get("uploaded_at",0) < LIFETIME-EXPIRY_MARGIN:
            self.log(task_id,"沿用原任务的上传文件。此历史上传没有 SHA-256，未计入跨文件内容缓存。")
            return
        self.update(task_id,stage="hashing",detail=f"校验待上传{media_label}的完整内容，查找可复用上传。",hash_bytes=0,hash_size=upload_size)
        hasher=hashlib.sha256()
        hashed,last=0,0.0
        with payload.open("rb") as source:
            while chunk:=source.read(4*1024*1024):
                check();hasher.update(chunk);hashed+=len(chunk)
                now=time.monotonic()
                if now-last>.3 or hashed==upload_size:
                    self.update(task_id,hash_bytes=hashed)
                    last=now
        digest=hasher.hexdigest()
        stat=video.stat()
        if [str(video),stat.st_size,stat.st_mtime_ns] != task["fingerprint"]:
            raise TaskError("文件在内容校验期间发生变化，请重新选择视频。")
        stat=payload.stat()
        if [stat.st_size,stat.st_mtime_ns] != upload_fingerprint:
            raise TaskError("待上传的文件在校验期间发生变化，请重新选择视频。")
        if task.get("content_sha256") and task["content_sha256"] != digest:
            raise TaskError("文件内容与原任务不一致，请新建任务。")
        self.update(task_id,content_sha256=digest)
        if task.get("file_id") and task.get("credential_scope")==scope and time.time()-task.get("uploaded_at",0) < LIFETIME-EXPIRY_MARGIN:
            return
        with self.lock:
            gate=self.upload_locks.setdefault((scope,digest),threading.Lock())
        while not gate.acquire(timeout=.25):
            check()
            self.update(task_id,detail="相同内容正在上传，等待复用其上传结果。")
        try:
            check()
            cached=None if task.get("force_upload") else self.upload_cache.get(scope,digest)
            if cached:
                task.update(file_id=cached["file_id"],uploaded_at=cached["uploaded_at"])
                self.upload_cache.touch(scope,digest)
                self.update(task_id,file_id=cached["file_id"],uploaded_at=cached["uploaded_at"],
                            credential_scope=scope,cache_reused=True,cache_expires_at=cached["expires_at"],bytes_uploaded=0,rate=0)
                self.log(task_id,"文件内容相同：已复用有效期内的 MediaKit file_id，跳过上传。","success")
                return
            self.update(task_id,stage="preparing",detail="未找到有效上传缓存，申请新的 MediaKit 上传地址。")
            self.log(task_id,"申请官方上传地址。")
            credentials=client.call("POST","/tools-sync/request-media-upload-url",json={})["result"]
            check()
            if credentials.get("method")!="PUT" or not credentials.get("upload_url","").startswith("https://"):
                raise TaskError("上传地址或上传方法不符合官方接口约定。")
            headers={entry["key"]:entry["value"] for entry in credentials.get("upload_headers",[])}
            if not any(k.lower()=="content-type" for k in headers):
                headers["Content-Type"]=({".m4a":"audio/mp4", ".mp3":"audio/mpeg", ".ogg":"audio/ogg", ".wav":"audio/wav", ".amr":"audio/amr"}.get(payload.suffix.lower())
                    if media_label=="音频" else mimetypes.guess_type(str(payload))[0]) or "application/octet-stream"
            self.update(task_id,stage="uploading",detail=f"正在将{media_label}上传至火山引擎。",bytes_uploaded=0,cache_reused=False)
            self.log(task_id,f"开始上传{media_label}；进度根据实际发送的字节数计算。")
            started,last_update=time.monotonic(),[0.0]
            def progress(sent):
                check();now=time.monotonic()
                if now-last_update[0]>=.3 or sent==upload_size:
                    self.update(task_id,bytes_uploaded=sent,rate=sent/max(now-started,.01))
                    last_update[0]=now
            with payload.open("rb") as stream:
                tracked=ProgressFile(stream,upload_size,progress,stop)
                uploaded=requests.put(credentials["upload_url"],data=tracked,headers=headers,timeout=(20,120))
                sent_digest=tracked.hasher.hexdigest()
                sent_bytes=stream.tell()
            check()
            if not uploaded.ok:
                raise TaskError(f"{media_label}上传失败（HTTP {uploaded.status_code}）。")
            if sent_digest!=digest or sent_bytes!=upload_size:
                raise TaskError("上传的数据与校验的文件内容不一致，未提交识别；请重新选择视频。")
            stat=video.stat()
            if [str(video),stat.st_size,stat.st_mtime_ns] != task["fingerprint"]:
                raise TaskError("原视频在上传期间发生变化，未提交识别。")
            file_id=credentials["file_id"]
            file_id=file_id if file_id.startswith("mediakit://") else "mediakit://"+file_id
            uploaded_at=time.time()
            cached=self.upload_cache.record(scope,digest,file_id,size=upload_size,name=video.name,uploaded_at=uploaded_at)
            task.update(file_id=file_id,uploaded_at=uploaded_at)
            self.update(task_id,file_id=file_id,uploaded_at=uploaded_at,cache_expires_at=cached["expires_at"],
                        credential_scope=scope,rate=0,bytes_uploaded=upload_size)
            self.log(task_id,"上传完成，已保存 file_id、完整内容 SHA-256 和 30 天到期时间。")
        finally:
            gate.release()

    def run_task(self, task_id, key):
        stop = self.events.setdefault(task_id, threading.Event())
        client = self.client_factory(key)
        client.stop_event = stop
        def check():
            if stop.is_set() or self.shutdown.is_set():
                raise Paused()
        try:
            with self.lock:
                task = dict(self.tasks[task_id])
            check()
            video = Path(task["video"])
            stat = video.stat()
            if [str(video), stat.st_size, stat.st_mtime_ns] != task["fingerprint"]:
                raise TaskError("原视频文件已发生变化，请新建任务。")
            if Path(task["output"]).exists():
                raise TaskError("字幕目标已存在，未覆盖。")
            self.update(task_id, started_at=task.get("started_at", time.time()))
            if task.get("task_id") and task.get("extract_audio"):
                self.clear_audio(task_id)
            if not task.get("task_id"):
                reference_ready=(task.get("extract_audio") and task.get("file_id")
                    and task.get("credential_scope")==credential_scope(key)
                    and time.time()-task.get("uploaded_at",0)<LIFETIME-EXPIRY_MARGIN)
                if not reference_ready:
                    payload=self.prepare_audio_input(task_id,task,check)
                    self.ensure_upload(task_id,task,key,client,stop,check,payload)
                if task.get("extract_audio"):
                    self.clear_audio(task_id)
                check()
                self.update(task_id, stage="submitting", detail="提交纯语音识别任务，输出 SRT。")
                input_field="audio_url" if task.get("upload_kind")=="audio" else "video_url"
                body = {input_field: task["file_id"], "transcription_mode": "asr_only", "output_format": "srt",
                        "enable_speaker_info": task["speaker_info"], "client_token": task["client_token"]}
                if task["language"] != "auto":
                    body["language"] = task["language"]
                result = client.call("POST", "/tools/smart-transcribe", json=body)
                # Persist the accepted task even if pause was requested while POST was in flight.
                task["task_id"] = result["task_id"]
                self.update(task_id, task_id=task["task_id"], cloud_started_at=time.time())
                self.log(task_id, "云端任务已提交。后续恢复将查询此任务，避免重复提交。")
            check()
            self.update(task_id, stage="recognizing", detail="云端正在识别。服务未提供识别百分比，请耐心等待。")
            errors = 0
            while True:
                check()
                try:
                    result = client.call("GET", "/tasks/" + quote(task["task_id"], safe=""))
                    errors = 0
                except TaskError:
                    errors += 1
                    if errors >= 4:
                        raise
                    self.log(task_id, f"暂未取到云端状态，稍后重试（{errors}/3）。", "warning")
                    if stop.wait(30):
                        raise Paused()
                    continue
                check()
                status = result.get("status")
                if status == "failed":
                    self.update(task_id, cloud_failed=True)
                    cloud_error=result.get("error") or {}
                    error_code=cloud_error.get("code","TaskFailed")
                    if error_code in {"DownloadFileError","DownloadFailed","MediaNotFound","FileNotFound"}:
                        current=self.tasks[task_id]
                        if current.get("cache_reused") and current.get("content_sha256"):
                            self.upload_cache.invalidate(credential_scope(key),current["content_sha256"])
                            self.log(task_id,"云端无法读取复用的文件，已将该缓存标记失效；可勾选强制重新上传后新建任务。","warning")
                    raise ApiFailure(error_code,result.get("request_id",""),path="/tools/smart-transcribe",
                                     message=safe_service_message(cloud_error.get("message",""),key),
                                     param=cloud_error.get("param",""))
                if status == "completed":
                    self.update(task_id, cloud_finished=True)
                    subtitle_url = (result.get("result") or {}).get("subtitle_url")
                    if not subtitle_url or not subtitle_url.startswith("https://"):
                        raise TaskError("云端任务完成但未返回有效字幕链接，可能没有识别到人声。")
                    self.update(task_id, stage="downloading", detail="下载并检查字幕时间轴。")
                    self.log(task_id, "云端识别完成，正在下载字幕。")
                    subtitle = requests.get(subtitle_url, timeout=(20, 90))
                    check()
                    if not subtitle.ok:
                        raise TaskError(f"字幕下载失败（HTTP {subtitle.status_code}）。链接生成后 24 小时有效。")
                    text, count = validate_srt(subtitle.content.decode("utf-8-sig"))
                    if task.get("upload_kind")=="audio" and task.get("audio_offset_ms"):
                        text,count=validate_srt(shift_srt(text,task["audio_offset_ms"]))
                    output = Path(task["output"])
                    # Exclusive creation: never replace an existing user subtitle.
                    with output.open("x", encoding="utf-8-sig", newline="\n") as target:
                        target.write(text)
                    self.update(task_id, stage="completed", detail=f"已保存 {count} 条字幕。", cue_count=count,
                                finished_at=time.time(), rate=0)
                    self.log(task_id, f"字幕已保存至：{output}", "success")
                    return
                if status != "running":
                    raise TaskError(f"服务返回未识别的任务状态：{status}。保留原任务，可稍后继续。")
                if stop.wait(30):
                    raise Paused()
        except Paused:
            self.update(task_id, stage="paused", detail="已暂停本地等待，云端已提交的任务不会取消。", rate=0)
        except (requests.RequestException, OSError, ValueError, KeyError, TaskError, ApiFailure) as exc:
            if stop.is_set():
                self.update(task_id, stage="paused", detail="已暂停，可继续原任务。", rate=0)
            else:
                # requests exception strings may embed signed URLs; only expose their type.
                message = (f"网络传输失败（{type(exc).__name__}），可继续任务。"
                           if isinstance(exc, requests.RequestException) else str(exc))
                self.update(task_id, stage="failed", detail=message, error=message, rate=0)
                if isinstance(exc, ApiFailure):
                    self.update(task_id, error_code=exc.code, error_stage=exc.path,
                                request_id=exc.request_id, http_status=exc.http_status,
                                cloud_message=exc.cloud_message, error_param=exc.param)
                self.log(task_id, message, "error")
        except Exception as exc:
            message = f"本地处理遇到异常（{type(exc).__name__}）。任务记录已保留。"
            self.update(task_id, stage="failed", detail=message, error=message, rate=0)
            self.log(task_id, message, "error")
        finally:
            client.close()


def native_picker(kind, initial=""):
    script = ROOT / "picker.py"
    python = Path(sys.executable).with_name("python.exe") if os.name == "nt" else Path(sys.executable)
    result = subprocess.run([str(python), str(script), kind, initial], capture_output=True,
                            encoding="utf-8", timeout=300,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode != 0:
        raise ValueError("文件选择窗口未能完成，请手动填写完整路径。")
    if kind == "video":
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise ValueError("文件选择返回格式无效。") from None
    return result.stdout.strip()


class Handler(BaseHTTPRequestHandler):
    server_version = "VideoTrans/1.2"

    def log_message(self, *args):
        pass  # Never log URLs, API keys, request bodies or signed download links.

    def allowed(self, mutation=False):
        host = self.headers.get("Host", "")
        permitted = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if host not in permitted:
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{h}" for h in permitted}:
            return False
        return not mutation or secrets.compare_digest(self.headers.get("X-VideoTrans-Token", ""), self.server.token)

    def send(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_bytes(body, "application/json; charset=utf-8", status)

    def send_bytes(self, body, content_type, status=200, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for key, val in (extra or {}).items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.allowed():
            self.send({"error": "请求来源不允许。"}, 403)
            return
        route = urlsplit(self.path).path
        try:
            if route == "/api/health":
                self.send({"app": "VideoTrans", "version": "1.2.0"})
            elif route == "/api/bootstrap":
                self.send({"token": self.server.token, "default_video": "",
                           "app_dir": str(ROOT), **self.server.manager.snapshot()})
            elif route == "/api/tasks":
                self.send(self.server.manager.snapshot())
            elif route == "/api/cache":
                manager=self.server.manager
                self.send({"entries":manager.upload_cache.public(credential_scope(manager.key)) if manager.key else []})
            elif route.startswith("/api/download/"):
                with self.server.manager.lock:
                    task = self.server.manager.tasks[route.rsplit("/", 1)[1]]
                    if task["stage"] != "completed":
                        raise ValueError("此任务尚未生成字幕。")
                    output = Path(task["output"])
                self.send_bytes(output.read_bytes(), "application/x-subrip; charset=utf-8",
                                extra={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(output.name)})
            else:
                filename = {"/": "index.html", "/app.js": "app.js", "/styles.css": "styles.css",
                            "/favicon.svg": "favicon.svg"}.get(route)
                if not filename:
                    self.send({"error": "页面不存在。"}, 404)
                    return
                types = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
                self.send_bytes((ROOT / "static" / filename).read_bytes(), types[Path(filename).suffix])
        except (OSError, KeyError, ValueError) as exc:
            self.send({"error": str(exc)}, 400)

    def do_POST(self):
        if not self.allowed(mutation=True):
            self.send({"error": "请求验证失败，请刷新页面后再试。"}, 403)
            return
        try:
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                raise ValueError("请求格式必须是 JSON。")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 524288:
                raise ValueError("请求长度不正确。")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("请求内容必须是对象。")
            manager = self.server.manager
            route = urlsplit(self.path).path
            if route == "/api/key":
                key = body.get("api_key") or manager.key
                manager.set_key(key, remember=bool(body.get("remember")))
                self.send({"ok": True})
            elif route == "/api/key/forget":
                with manager.lock:
                    manager.key = ""
                    manager.credential_store.clear()
                self.send({"ok": True})
            elif route == "/api/shutdown":
                self.send({"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            elif route == "/api/probe":
                video = Path(str(body.get("video", ""))).resolve(strict=True)
                self.send({**inspect_video(video), "name": video.name, "video": str(video),
                           "default_output": str(video.with_suffix(".srt"))})
            elif route == "/api/probe-batch":
                paths = body.get("videos", [])
                if not isinstance(paths, list) or not 1 <= len(paths) <= 100:
                    raise ValueError("每批请选择 1 至 100 个视频。")
                videos = []
                for value in paths:
                    try:
                        video = Path(value).resolve(strict=True)
                        videos.append({**inspect_video(video), "name": video.name, "video": str(video)})
                    except (ValueError, OSError, TaskError) as exc:
                        videos.append({"video": str(value), "name": Path(str(value)).name, "error": str(exc)})
                self.send({"videos": videos})
            elif route == "/api/concurrency":
                manager.set_parallelism(body.get("parallelism"))
                self.send({"ok": True, "parallelism": manager.parallelism})
            elif route == "/api/pick":
                kind = body.get("kind")
                if kind not in {"video", "output", "directory"}:
                    raise ValueError("文件选择类型无效。")
                if not manager.picker_lock.acquire(blocking=False):
                    raise ValueError("已有文件选择窗口，请先完成该窗口。")
                try:
                    picked = native_picker(kind, str(body.get("initial", "")))
                    self.send({"paths": picked, "path": picked[0] if picked else ""}
                              if kind == "video" else {"path": picked})
                finally:
                    manager.picker_lock.release()
            elif route == "/api/tasks":
                self.send({"task": manager.create(body)})
            elif route == "/api/tasks/batch":
                self.send(manager.create_batch(body))
            elif route.startswith("/api/tasks/"):
                parts = route.split("/")
                task_id, action = parts[3], parts[4]
                if action == "pause":
                    manager.pause(task_id)
                elif action == "resume":
                    manager.resume(task_id)
                elif action == "open-folder":
                    with manager.lock:
                        directory = Path(manager.tasks[task_id]["output"]).parent
                    os.startfile(str(directory))
                else:
                    raise ValueError("未知操作。")
                self.send({"ok": True})
            else:
                self.send({"error": "接口不存在。"}, 404)
        except (OSError, ValueError, KeyError, IndexError, TaskError, subprocess.TimeoutExpired) as exc:
            self.send({"error": str(exc)}, 400)


def main():
    parser = argparse.ArgumentParser(description="VideoTrans 本地 Web 字幕应用")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    # Reuse a running instance of this app, rather than starting duplicate task workers.
    try:
        result = requests.get(f"http://127.0.0.1:{args.port}/api/health", timeout=.8)
        if result.ok and result.json().get("app") == "VideoTrans":
            if args.open_browser:
                webbrowser.open(f"http://127.0.0.1:{args.port}")
            return
    except (requests.RequestException, ValueError):
        pass
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.manager = Manager(args.data_dir)
    server.token = secrets.token_urlsafe(32)
    url = f"http://127.0.0.1:{args.port}"
    print(f"VideoTrans ready: {url}", flush=True)
    if args.open_browser:
        threading.Timer(.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.manager.shutdown.set()
        for event in server.manager.events.values():
            event.set()
        server.manager.key = ""
        server.server_close()


if __name__ == "__main__":
    main()
