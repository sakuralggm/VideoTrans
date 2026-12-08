"""Copy a video's first audio stream locally; never transcode or access the network."""
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading

from media import TaskError, validate_srt

ROOT = Path(__file__).resolve().parent
AUDIO_LIMIT = 512_000_000
FORMATS = {"aac": ".m4a", "mp3": ".mp3", "opus": ".ogg", "vorbis": ".ogg",
           "speex": ".ogg", "amr_nb": ".amr", "amr_wb": ".amr",
           "pcm_s16le": ".wav", "pcm_s24le": ".wav", "pcm_s32le": ".wav",
           "pcm_u8": ".wav", "pcm_alaw": ".wav", "pcm_mulaw": ".wav"}
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class AudioUnavailable(TaskError):
    """Stream copy cannot be used; the original video remains a valid fallback."""


def find_tools():
    configured = os.environ.get("VIDEOTRANS_FFMPEG_DIR")
    candidates = ([Path(configured)] if configured else []) + [ROOT / "tools" / "ffmpeg", ROOT / "tools"]
    executable = shutil.which("ffmpeg")
    if executable:
        candidates.append(Path(executable).parent)
    if os.name == "nt":
        candidates += [ROOT.parent / "dandanplay" / "ffmpeg"]
    suffix = ".exe" if os.name == "nt" else ""
    for folder in candidates:
        ffmpeg, ffprobe = folder / ("ffmpeg" + suffix), folder / ("ffprobe" + suffix)
        if ffmpeg.is_file() and ffprobe.is_file():
            return ffmpeg, ffprobe
    raise AudioUnavailable("未找到 FFmpeg 与 ffprobe，将上传原视频。")


def probe_audio(ffprobe, path):
    try:
        result = subprocess.run([str(ffprobe), "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=codec_name,start_time,duration,sample_rate,channels:format=start_time,duration",
            "-of", "json", str(path)], capture_output=True, encoding="utf-8", errors="replace",
            timeout=30, creationflags=FLAGS)
        data = json.loads(result.stdout)
        stream = data["streams"][0]
        if result.returncode or not stream.get("codec_name"):
            raise ValueError()
        return stream, data.get("format", {})
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        raise AudioUnavailable("无法检查原音轨，将上传原视频。") from None


def digest_file(path, check):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(4 * 1024 * 1024):
            check()
            digest.update(chunk)
    check()
    return digest.hexdigest()


def number(*values):
    for value in values:
        try:
            result = float(value)
            if math.isfinite(result):
                return result
        except (ValueError, TypeError):
            pass
    return 0.0


def extract_audio(video, directory, source_sha256, check, progress=lambda value: None):
    """Return a validated stream-copy artifact, reusing a complete interrupted upload."""
    check()
    directory = Path(directory)
    manifest = directory / "audio.json"
    if manifest.is_file():
        try:
            cached = json.loads(manifest.read_text(encoding="utf-8"))
            name = cached["filename"]
            if name in {"audio" + ext for ext in FORMATS.values()}:
                path = directory / name
                if (cached["source_sha256"] == source_sha256 and path.is_file()
                    and path.stat().st_size == cached["size"]
                    and digest_file(path, check) == cached["sha256"]):
                    return {**cached, "path": path, "reused": True}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    ffmpeg, ffprobe = find_tools()
    stream, container = probe_audio(ffprobe, video)
    check()
    codec = stream["codec_name"]
    if codec not in FORMATS:
        raise AudioUnavailable(f"原音轨编码 {codec} 不适合直接作为音频输入，将上传原视频；不会重新编码。")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ("audio" + FORMATS[codec])
    partial = directory / ("audio.partial" + FORMATS[codec])
    partial.unlink(missing_ok=True)
    duration = number(stream.get("duration"), container.get("duration"))
    offset_ms = round((number(stream.get("start_time"), container.get("start_time"))
                       - number(container.get("start_time"))) * 1000)
    if duration <= 0:
        raise AudioUnavailable("无法确定音轨时间轴，将上传原视频。")
    # Copy packets, remove unrelated metadata, and normalize the standalone audio start.
    command = [str(ffmpeg), "-hide_banner", "-nostdin", "-v", "error", "-n", "-i", str(video),
        "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "copy", "-map_metadata", "-1",
        "-map_chapters", "-1", "-fflags", "+bitexact", "-avoid_negative_ts", "make_zero",
        "-nostats", "-progress", "pipe:1", str(partial)]
    process = None
    reported = [0.0]
    reader = None
    try:
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors,
                text=True, encoding="utf-8", errors="replace", creationflags=FLAGS)
            def read_progress():
                for line in process.stdout:
                    if line.startswith("out_time_us="):
                        try:
                            reported[0] = max(0, int(line.split("=", 1)[1]) / 1_000_000)
                        except ValueError:
                            pass
            reader = threading.Thread(target=read_progress, daemon=True)
            reader.start()
            while True:
                check()
                if duration > 0:
                    progress(min(99, reported[0] / duration * 100))
                try:
                    process.wait(timeout=.15)
                    break
                except subprocess.TimeoutExpired:
                    continue
            reader.join(2)
            check()
            if process.returncode:
                raise AudioUnavailable("无法直接提取原音轨，将上传原视频；不会重新编码。")
        size = partial.stat().st_size
        if not size or size > AUDIO_LIMIT:
            raise AudioUnavailable("提取的音轨为空或超过音频接口的 512 MB 限制，将上传原视频。")
        copied, copied_container = probe_audio(ffprobe, partial)
        if any(copied.get(field) != stream.get(field) for field in ("codec_name", "sample_rate", "channels")):
            raise AudioUnavailable("音轨参数校验未通过，将上传原视频。")
        copied_start = number(copied.get("start_time"), copied_container.get("start_time"))
        if abs(copied_start) > .1:
            raise AudioUnavailable("独立音轨未能从零开始，改为上传原视频以保留字幕时间轴。")
        copied_duration = number(copied.get("duration"), copied_container.get("duration"))
        if duration <= 0 or abs(copied_duration - duration) > .5:
            raise AudioUnavailable("提取前后音轨时长不一致，将上传原视频。")
        checksum = digest_file(partial, check)
        check()
        partial.replace(path)
        metadata = dict(filename=path.name, size=size, codec=codec, offset_ms=offset_ms,
                        source_sha256=source_sha256, sha256=checksum)
        temporary = manifest.with_suffix(".tmp")
        temporary.write_text(json.dumps(metadata), encoding="utf-8")
        temporary.replace(manifest)
        progress(100)
        return {**metadata, "path": path, "reused": False}
    except OSError:
        raise AudioUnavailable("无法在本机生成临时音轨，将上传原视频。") from None
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
            if reader is not None:
                reader.join(2)
            if process.stdout is not None:
                process.stdout.close()
        partial.unlink(missing_ok=True)


def cleanup_audio(directory):
    """Remove only this app's generated filenames, never a source video or user audio."""
    directory = Path(directory)
    for ext in set(FORMATS.values()):
        (directory / ("audio" + ext)).unlink(missing_ok=True)
        (directory / ("audio.partial" + ext)).unlink(missing_ok=True)
    (directory / "audio.json").unlink(missing_ok=True)
    (directory / "audio.tmp").unlink(missing_ok=True)
    if directory.is_dir():
        directory.rmdir()


def shift_srt(text, offset_ms):
    if not offset_ms:
        return text
    def milliseconds(stamp):
        h, m, tail = stamp.split(":")
        s, ms = tail.split(",")
        return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)
    def stamp(value):
        seconds, ms = divmod(value, 1000)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"
    output = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        start, end = lines[1].split(" --> ")
        start, end = max(0, milliseconds(start) + offset_ms), max(0, milliseconds(end) + offset_ms)
        if end <= start:
            continue
        lines[0] = str(len(output) + 1)
        lines[1] = f"{stamp(start)} --> {stamp(end)}"
        output.append("\n".join(lines))
    shifted, _ = validate_srt("\n\n".join(output))
    return shifted
