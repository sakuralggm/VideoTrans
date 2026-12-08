# Local MP4 inspection and SRT validation.
from pathlib import Path
import re
import struct



class TaskError(Exception):
    pass


def boxes(stream, start, end):
    pos = start
    while pos + 8 <= end:
        stream.seek(pos)
        header = stream.read(8)
        if len(header) != 8:
            break
        size, kind = struct.unpack(">I4s", header)
        head = 8
        if size == 1:
            extra = stream.read(8)
            if len(extra) != 8:
                break
            size = struct.unpack(">Q", extra)[0]
            head = 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            break
        yield kind, pos + head, pos + size
        pos += size


def inspect_video(path):
    size = path.stat().st_size
    info = {"size_bytes": size, "duration_seconds": None, "audio_tracks": 0}
    with path.open("rb") as stream:
        def walk(start, end):
            for kind, payload, limit in boxes(stream, start, end):
                if kind in (b"moov", b"trak", b"mdia"):
                    walk(payload, limit)
                elif kind == b"mvhd":
                    stream.seek(payload)
                    data = stream.read(min(36, limit - payload))
                    if len(data) >= 20 and data[0] == 0:
                        rate, duration = struct.unpack_from(">II", data, 12)
                        if rate and duration != 0xffffffff:
                            info["duration_seconds"] = duration / rate
                    elif len(data) >= 32 and data[0] == 1:
                        rate, duration = struct.unpack_from(">IQ", data, 20)
                        if rate and duration != 0xffffffffffffffff:
                            info["duration_seconds"] = duration / rate
                elif kind == b"hdlr":
                    stream.seek(payload)
                    data = stream.read(min(12, limit - payload))
                    if data[8:12] == b"soun":
                        info["audio_tracks"] += 1
        walk(0, size)
    if size > 5_000_000_000:
        raise TaskError("文件超过本脚本按 5 GB 检查的上传限制。")
    if not info["audio_tracks"]:
        raise TaskError("MP4 中未找到音轨。")
    if info["duration_seconds"] is None:
        raise TaskError("无法读取视频时长，请先确认 MP4 文件是否完整。")
    if info["duration_seconds"] > 5 * 3600:
        raise TaskError("视频超过字幕接口的 5 小时限制，需要先分段。")
    return info


def validate_srt(text):
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    chunks = re.split(r"\n\s*\n", text) if text else []
    previous = -1
    def milliseconds(groups):
        h, m, s, ms = map(int, groups)
        if m >= 60 or s >= 60:
            raise TaskError("字幕文件包含无效时间戳。")
        return ((h * 60 + m) * 60 + s) * 1000 + ms
    for block in chunks:
        lines = block.splitlines()
        if len(lines) < 3 or not lines[0].strip().isdigit():
            raise TaskError("下载内容不是完整的 SRT 字幕。")
        match = re.fullmatch(
            r"(\d{2,}):(\d{2}):(\d{2}),(\d{3})\s+-->\s+"
            r"(\d{2,}):(\d{2}):(\d{2}),(\d{3})", lines[1].strip()
        )
        if not match:
            raise TaskError("字幕时间轴格式不符合 SRT 标准。")
        start = milliseconds(match.groups()[:4])
        end = milliseconds(match.groups()[4:])
        if start < previous or end < start or not "".join(lines[2:]).strip():
            raise TaskError("字幕包含无效时间顺序或空文本。")
        previous = start
    if not chunks:
        raise TaskError("未得到有效字幕，可能没有识别到人声。")
    return text + "\n", len(chunks)
