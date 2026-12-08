"""Native Windows path selection for the localhost web app."""
import sys
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog

sys.stdout.reconfigure(encoding="utf-8")
root = tk.Tk()
root.title("VideoTrans - 文件选择")
root.geometry("460x105+640+350")
root.configure(bg="#f5f8fd")
tk.Label(root, text="请在文件选择窗口中选择视频或字幕保存位置。", bg="#f5f8fd",
         fg="#526782", font=("Microsoft YaHei UI", 11), padx=18, pady=25).pack()
root.attributes("-topmost", True)
root.update()
initial = Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else Path.home()
folder = initial.parent if initial.suffix else initial
if not folder.is_dir():
    folder = Path.home()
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
print(json.dumps(list(selected), ensure_ascii=False) if sys.argv[1] == "video" else selected or "")
