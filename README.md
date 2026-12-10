# VideoTrans

运行在本机的 Web 字幕工作台：选择本地视频，经火山引擎 AI MediaKit 与豆包语音生成 SRT 字幕。

目前主要是windows平台，有一些平台特有的程序,。

本项目初版是vibecoding的产物，但后期加入人工打磨细节，确保用的舒心。

<img width="3810" height="1864" alt="PixPin_2026-12-10_15-13-54" src="https://github.com/user-attachments/assets/29bcb498-5e23-406f-a398-9bb4cfaa0362" />

## 常用链接

1. [调用的 API 文档](https://docs.volcengine.com/docs/doubao-voice/task-submission-http-1?lang=zh&_vtm_=a106466.b106468.0_0.0_0.0.271_7716842951519241764)
2. [费用管理](https://console.volcengine.com/finance/account-overview)
3. [豆包语音控制台](https://console.volcengine.com/speech/new/overview?chargeType=postpaid&productQueryId=10039&projectName=default)
4. [AI MediaKit 控制台](https://console.volcengine.com/imp/ai-mediakit/settings?projectName=default)

## 启动

准备 Windows、Python 3.10 或更新版本，然后在软件目录运行：

```powershell
python -m pip install -r requirements.txt
python app.py --open-browser
```

Windows 可以双击 `VideoTrans.exe` 启动，或右键选择“固定到开始”（部分 Windows 版本需先点“显示更多选项”）。默认地址为 [http://127.0.0.1:8765](http://127.0.0.1:8765)，服务仅监听本机。

启动时会显示浅色提示窗口，包含当前步骤、动态进度条与已等待时间；服务就绪后自动打开网页并关闭提示。关闭提示只隐藏窗口，启动会继续。启动器会复用已运行的本地服务；启动失败时弹出提示，启动日志位于 `data/startup.log`。旧的 CMD、VBS 启动入口已移除。

EXE 是启动器，仍依赖上述 Python 环境及完整的软件目录，请勿单独移动它；桌面或开始菜单应使用快捷方式。可设置 `VIDEOTRANS_PYTHON` 环境变量指定 `python.exe`，否则依次查找项目虚拟环境、`python/`、同级 `miniconda3/` 及系统 Python。从 Git 克隆后，在 Windows PowerShell 中运行下列命令生成 EXE（需要 Windows 的 .NET Framework 4.8/WPF 环境，使用系统自带编译器，无需下载打包依赖）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build-launcher.ps1
```

在“接入与高级设置”中填写 **AI MediaKit 专用 API Key**，并在 MediaKit 控制台完成豆包语音授权。豆包语音控制台的 API Key、Access Token 与 MediaKit Key 不同。

## 使用

- 支持 MP4、MOV、M4V，每批最多选择 100 个视频，同时处理数量可设为 1～20，其余自动排队。实际可用并发取决于账号服务配额。
- 视频选择器记住上次选中视频所在的文件夹，刷新页面或重启后仍有效；取消选择不改变记录。目录失效时回退到当前输入路径或用户目录。
- 字幕默认与视频同目录、同名，使用 `.srt` 后缀；可指定单个输出文件或批量输出文件夹，已有字幕不会被覆盖。
- 新建任务、本次提交和当前任务详情在桌面宽度下等高显示。新建任务栏只有视频列表单独滚动，任务列表与日志也各自滚动。
- 本次提交支持按视频名称搜索和状态筛选；历史记录与上传缓存支持名称搜索、固定表头和内部滚动。
- 历史记录与上传缓存可自动对齐到可视区域。在高级设置中可开关自动对齐，将动画时长调节为 0.3～2 秒；设置保存在当前浏览器，立即生效。
- 成功上传的文件按完整内容 SHA-256 匹配，在有效期内可复用；再次识别仍会消耗语音识别用量。
- 默认优先用 FFmpeg 直接提取第一条原音轨后上传，不重新编码。上传量按音频大小计算，字幕仍保存为原视频同名 `.srt`；不兼容或音频超过接口限制时会上传原视频。
- 可暂停本地等待并继续已有任务。关闭或刷新网页不停止后端；点击“退出本地服务”会停止服务。

## 改造

先把这句话复制给coding agent，安装火山引擎技能包再提出你的需求有助于提升效率。

```
请阅读 https://docs.volcengine.com/docs/zh/agent-toolkit/agent-auto-install-guide.md ，为当前 Agent 安装火山引擎技能包。并阅读‌了解https://docs.volcengine.com/docs/intelligent-processing/submit-intelligent-accurate-subtitle-recognition-task-api?lang=zh的文档内容
```

## 本机数据

`data/` 在运行时自动创建，包含任务记录、上传缓存，以及可选的 Windows DPAPI 加密凭证。这些数据不提交到 Git。未勾选“在本机记住”时，凭证仅用于当前后端进程。

重新启动后端后，未完成任务可从“已暂停”状态继续；仅更新前端文件时刷新网页即可，不需要重启后端。

## 本地音轨提取

音频上传使用 [MediaKit 智能精准字幕识别接口](https://docs.volcengine.com/docs/6448/2744580) 的 `audio_url` 参数，仍可直接输出 SRT。

需要同时具备 `ffmpeg` 和 `ffprobe`。程序会查找 `tools/ffmpeg/`、`tools/`、系统 PATH，以及本软件同级的 `dandanplay/ffmpeg/`（Windows）。也可以通过环境变量 `VIDEOTRANS_FFMPEG_DIR` 指定这两个程序所在目录。工具二进制不提交到 Git。

在“接入与高级设置 → 识别选项”中可关闭“优先直接提取原音轨后上传”。提取使用音频流复制，不降低码率、不去除静音；若音轨相对视频有起始偏移，保存 SRT 时会应用对应偏移。

临时音频只写入 `data/audio-temp/<任务编号>/`。上传成功并持久化云端文件标识后删除；上传失败或暂停时保留，重试前校验原视频和临时音频内容。上传缓存匹配的是实际上传内容，提取模式下为音频的完整 SHA-256。旧任务继续沿用创建时的流程与原云端任务编号。

该功能需要加载更新后的后端。若当前仍有任务运行，请等任务结束后再重启本地服务。

## 验证

离线测试使用临时目录与模拟响应，不向火山引擎提交识别任务：

```powershell
python -m unittest discover -s tests
```

更多接入与恢复说明见 `使用说明.txt`。
