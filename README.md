# VideoTrans

运行在本机的 Web 字幕工作台：选择本地视频，经火山引擎 AI MediaKit 与豆包语音生成 SRT 字幕。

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

也可以双击 `start.cmd` 或 `启动字幕工作台.vbs`。默认地址为 <http://127.0.0.1:8765>，服务仅监听本机。

在“接入与高级设置”中填写 **AI MediaKit 专用 API Key**，并在 MediaKit 控制台完成豆包语音授权。豆包语音控制台的 API Key、Access Token 与 MediaKit Key 不同。

## 使用

- 支持 MP4、MOV、M4V，每批最多选择 100 个视频，同时处理数量可设为 1～20，其余自动排队。实际可用并发取决于账号服务配额。
- 字幕默认与视频同目录、同名，使用 `.srt` 后缀；可指定单个输出文件或批量输出文件夹，已有字幕不会被覆盖。
- 新建任务、本次提交和当前任务详情在桌面宽度下等高显示。新建任务栏只有视频列表单独滚动，任务列表与日志也各自滚动。
- 本次提交支持按视频名称搜索和状态筛选；历史记录与上传缓存支持名称搜索、固定表头和内部滚动。
- 历史记录与上传缓存可自动对齐到可视区域。在高级设置中可开关自动对齐，将动画时长调节为 0.3～2 秒；设置保存在当前浏览器，立即生效。
- 成功上传的文件按完整内容 SHA-256 匹配，在有效期内可复用；再次识别仍会消耗语音识别用量。
- 可暂停本地等待并继续已有任务。关闭或刷新网页不停止后端；点击“退出本地服务”会停止服务。

## 本机数据

`data/` 在运行时自动创建，包含任务记录、上传缓存，以及可选的 Windows DPAPI 加密凭证。这些数据不提交到 Git。未勾选“在本机记住”时，凭证仅用于当前后端进程。

重新启动后端后，未完成任务可从“已暂停”状态继续；仅更新前端文件时刷新网页即可，不需要重启后端。

## 验证

离线测试使用临时目录与模拟响应，不向火山引擎提交识别任务：

```powershell
python -m unittest discover -s tests
```

更多接入与恢复说明见 `使用说明.txt`。
