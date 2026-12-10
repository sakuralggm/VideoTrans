"""Native Windows path selection for the localhost web app."""
import ctypes
import sys
import json
from pathlib import Path
import tempfile


STATE_FILE = Path(__file__).resolve().parent / "data" / "picker-state.json"


def initial_directory(kind, initial="", state_file=STATE_FILE):
    if kind == "video":
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
            saved = state.get("last_video_directory") if isinstance(state, dict) else None
            if isinstance(saved, str) and saved:
                directory = Path(saved)
                if directory.is_absolute() and directory.is_dir():
                    return directory
        except (OSError, ValueError):
            pass
    try:
        if initial:
            path = Path(initial)
            if path.is_dir():
                return path
            if path.suffix and path.parent.is_dir():
                return path.parent
    except (OSError, ValueError):
        pass
    return Path.home()


def remember_video_directory(selected, state_file=STATE_FILE):
    # A cancelled dialog must leave the previous choice intact.
    if not selected:
        return
    temporary = None
    try:
        directory = Path(selected[0]).resolve().parent
        if not directory.is_dir():
            return
        state_file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state_file.parent,
                                         prefix="picker-state-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump({"last_video_directory": str(directory)}, handle, ensure_ascii=False)
        temporary.replace(state_file)
    except (OSError, ValueError):
        pass  # Preference persistence must not discard the user's file selection.
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def enable_high_dpi():
    """Opt in before importing Tk or creating any windows."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        set_context = user32.SetProcessDpiAwarenessContext
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = ctypes.c_int
        if set_context(ctypes.c_void_p(-4)):  # Per-monitor v2.
            return
        if ctypes.get_last_error() == 5:  # Host already chose a context.
            return
    except (AttributeError, OSError):
        pass
    try:
        set_awareness = ctypes.WinDLL("shcore").SetProcessDpiAwareness
        set_awareness.argtypes = [ctypes.c_int]
        set_awareness.restype = ctypes.c_long
        if set_awareness(2) in (0, -2147024891):  # Success or E_ACCESSDENIED.
            return
    except (AttributeError, OSError):
        pass
    try:
        set_aware = ctypes.WinDLL("user32").SetProcessDPIAware
        set_aware.argtypes = []
        set_aware.restype = ctypes.c_int
        set_aware()
    except (AttributeError, OSError):
        pass

def main():
    enable_high_dpi()
    import tkinter as tk
    from tkinter import filedialog

    sys.stdout.reconfigure(encoding="utf-8")
    root = tk.Tk()
    # Only show the native dialog, without a second helper window.
    root.withdraw()
    root.attributes("-topmost", True)
    root.update_idletasks()
    initial = Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else Path.home()
    folder = initial_directory(sys.argv[1], str(initial))
    if sys.argv[1] == "video":
        selected = filedialog.askopenfilenames(parent=root, title="选择视频（可按 Ctrl 或 Shift 多选）", initialdir=str(folder),
            filetypes=[("视频文件", "*.mp4 *.mov *.m4v"), ("所有文件", "*.*")])
    elif sys.argv[1] == "directory":
        selected = filedialog.askdirectory(parent=root, title="选择字幕保存文件夹", initialdir=str(folder))
    else:
        selected = filedialog.asksaveasfilename(parent=root, title="保存 SRT 字幕", initialdir=str(folder),
            initialfile=initial.name if initial.suffix else "字幕.srt", defaultextension=".srt",
            filetypes=[("SRT 字幕", "*.srt")])
    root.destroy()
    if sys.argv[1] == "video":
        remember_video_directory(selected)
    print(json.dumps(list(selected), ensure_ascii=False) if sys.argv[1] == "video" else selected or "")


if __name__ == "__main__":
    main()
