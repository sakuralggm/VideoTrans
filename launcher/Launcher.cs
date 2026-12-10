using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.Versioning;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Threading;

[assembly: AssemblyTitle("VideoTrans")]
[assembly: AssemblyDescription("VideoTrans 本地字幕工作台启动器")]
[assembly: AssemblyProduct("VideoTrans")]
[assembly: AssemblyVersion("1.3.0.0")]
[assembly: TargetFramework(".NETFramework,Version=v4.8")]

internal static class Launcher
{
    private static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;

    [STAThread]
    private static int Main(string[] args)
    {
        AppContext.SetSwitch("Switch.System.Windows.DoNotScaleForDpiChanges", false);
        try
        {
            int port = 8765;
            bool browser = true;
            bool preview = false;
            string data = Path.Combine(Root, "data");
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--no-browser") browser = false;
                else if (args[i] == "--preview") preview = true;
                else if (args[i] == "--port" && i + 1 < args.Length)
                {
                    port = int.Parse(args[++i]);
                    if (port < 1 || port > 65535) throw new ArgumentException("端口应为 1～65535。");
                }
                else if (args[i] == "--data-dir" && i + 1 < args.Length)
                    data = Path.GetFullPath(args[++i]);
                else throw new ArgumentException("无法识别启动参数：" + args[i]);
            }

            var application = new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
            var window = new StartupWindow(preview, report => StartServer(port, browser, data, report));
            application.Run(window);
            return window.ExitCode;
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "VideoTrans 启动提示", MessageBoxButton.OK, MessageBoxImage.Error);
            return 1;
        }
    }

    private static void StartServer(int port, bool browser, string data, Action<string> report)
    {
            string url = "http://127.0.0.1:" + port;
            report("正在检查本地服务…");
            // Serialize double-clicks without preventing later launches from opening the page.
            using (var gate = new Mutex(false, @"Local\VideoTrans.Launcher." + port))
            {
                bool acquired;
                try
                {
                    acquired = gate.WaitOne(0);
                    if (!acquired)
                    {
                        report("另一个窗口正在启动服务，请稍候…");
                        acquired = gate.WaitOne(30000);
                    }
                }
                catch (AbandonedMutexException) { acquired = true; }
                if (!acquired) throw new Exception("另一个启动器仍在启动服务，请稍后再试。");
                try
                {
                    bool listening = PortInUse(port);
                    if (!listening || !Healthy(url))
                    {
                        if (listening)
                            throw new Exception("端口 " + port + " 已被其他程序占用，请检查后再启动。");
                        if (!File.Exists(Path.Combine(Root, "app.py")))
                            throw new Exception("找不到 app.py。请把 VideoTrans.exe 放在完整的软件目录内，不要单独移动 EXE；可为它创建快捷方式。");

                        report("正在检查 Python 环境…");
                        var python = FindPython();
                        Directory.CreateDirectory(data);
                        string log = Path.Combine(data, "startup.log");
                        // Redirect within Python itself: the server survives the launcher's exit
                        // without inheriting a console or a pipe whose reader has disappeared.
                        const string boot = "import sys,runpy; " +
                            "sys.stdout=open(sys.argv[2],'w',encoding='utf-8',buffering=1); " +
                            "sys.stderr=sys.stdout; " +
                            "sys.argv=[sys.argv[1]]+sys.argv[3:]; " +
                            "runpy.run_path(sys.argv[0],run_name='__main__')";
                        var start = Hidden(python[0], python[1] + "-X utf8 -c " + Quote(boot) + " " +
                            Quote(Path.Combine(Root, "app.py")) + " " + Quote(log) +
                            " --port " + port + " --data-dir " + Quote(data));
                        report("正在启动本地字幕服务…");
                        using (var process = Process.Start(start))
                        {
                            var timer = Stopwatch.StartNew();
                            bool ready = false;
                            while (timer.ElapsedMilliseconds < 25000)
                            {
                                if (PortInUse(port) && Healthy(url)) { ready = true; break; }
                                if (process.HasExited)
                                    throw new Exception("本地服务启动失败，请查看：\n" + log +
                                        "\n\n退出码：" + process.ExitCode);
                                Thread.Sleep(150);
                            }
                            if (!ready)
                                throw new Exception("服务尚未在 25 秒内就绪，请稍后重试或查看：\n" + log +
                                    "\n\n启动器没有强制结束服务进程。");
                        }
                    }
                    report(browser ? "服务已就绪，正在打开网页…" : "本地字幕服务已就绪");
                    if (browser) Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
                }
                finally { gate.ReleaseMutex(); }
            }
    }

    private static ProcessStartInfo Hidden(string executable, string arguments)
    {
        var start = new ProcessStartInfo(executable, arguments) {
            WorkingDirectory = Root, UseShellExecute = false,
            CreateNoWindow = true, WindowStyle = ProcessWindowStyle.Hidden
        };
        start.EnvironmentVariables["PYTHONUTF8"] = "1";
        return start;
    }

    private static string[] FindPython()
    {
        var candidates = new List<string[]>();
        string configured = Environment.GetEnvironmentVariable("VIDEOTRANS_PYTHON");
        if (!string.IsNullOrWhiteSpace(configured))
            candidates.Add(new[] { configured, "" });
        foreach (string folder in new[] { ".venv", "venv" })
            candidates.Add(new[] { Path.Combine(Root, folder, "Scripts", "python.exe"), "" });
        candidates.Add(new[] { Path.Combine(Root, "python", "python.exe"), "" });
        candidates.Add(new[] { Path.GetFullPath(Path.Combine(Root, "..", "miniconda3", "python.exe")), "" });
        candidates.Add(new[] { "python.exe", "" });
        candidates.Add(new[] { "py.exe", "-3 " });
        foreach (var candidate in candidates)
        {
            if (Path.IsPathRooted(candidate[0]) && !File.Exists(candidate[0])) continue;
            try
            {
                var start = Hidden(candidate[0], candidate[1] + "-c " +
                    Quote("import sys; assert sys.version_info >= (3,10); import requests,tkinter"));
                start.RedirectStandardOutput = true;
                start.RedirectStandardError = true;
                using (var check = Process.Start(start))
                {
                    if (check.WaitForExit(5000))
                    {
                        if (check.ExitCode == 0) return candidate;
                    }
                    else { try { check.Kill(); } catch (InvalidOperationException) { } }
                }
            }
            catch (System.ComponentModel.Win32Exception) { }
        }
        throw new Exception("找不到可用的 Python 3.10+（需要 requests 和 tkinter）。\n\n" +
            "请先安装 Python，并在软件目录运行：\npython -m pip install -r requirements.txt\n\n" +
            "也可将 VIDEOTRANS_PYTHON 环境变量设为 python.exe 的完整路径。");
    }

    private static bool Healthy(string url)
    {
        try
        {
            var request = (HttpWebRequest)WebRequest.Create(url + "/api/health");
            request.Proxy = null;
            request.AllowAutoRedirect = false;
            request.Timeout = 800;
            request.ReadWriteTimeout = 800;
            using (var response = (HttpWebResponse)request.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
            {
                var buffer = new char[4097];
                int count = reader.ReadBlock(buffer, 0, buffer.Length);
                if (count > 4096) return false;
                var payload = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                    new string(buffer, 0, count));
                return payload != null && payload.ContainsKey("app") &&
                    string.Equals(payload["app"] as string, "VideoTrans", StringComparison.Ordinal);
            }
        }
        catch (WebException) { return false; }
        catch (IOException) { return false; }
        catch (ArgumentException) { return false; }
        catch (InvalidOperationException) { return false; }
    }

    private static bool PortInUse(int port)
    {
        using (var socket = new TcpClient())
        {
            try
            {
                var pending = socket.BeginConnect(IPAddress.Loopback, port, null, null);
                using (pending.AsyncWaitHandle)
                {
                    if (!pending.AsyncWaitHandle.WaitOne(300)) return false;
                    socket.EndConnect(pending);
                    return true;
                }
            }
            catch (SocketException) { return false; }
        }
    }

    // Windows CommandLineToArgvW-compatible quoting, including trailing backslashes.
    private static string Quote(string value)
    {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char item in value)
        {
            if (item == '\\') { slashes++; continue; }
            if (item == '"') result.Append('\\', slashes * 2 + 1);
            else result.Append('\\', slashes);
            result.Append(item);
            slashes = 0;
        }
        result.Append('\\', slashes * 2);
        return result.Append('"').ToString();
    }
}

internal sealed class StartupWindow : Window
{
    private readonly TextBlock status;
    private readonly TextBlock elapsed;
    private readonly DispatcherTimer clock;
    private readonly DispatcherTimer previewClock;
    private readonly Stopwatch waiting = Stopwatch.StartNew();
    private readonly Action<Action<string>> start;
    private readonly bool preview;
    private bool finished;
    private bool started;
    internal int ExitCode { get; private set; }

    internal StartupWindow(bool preview, Action<Action<string>> start)
    {
        this.preview = preview;
        this.start = start;
        Title = preview ? "VideoTrans · 启动提示预览" : "VideoTrans";
        Width = 480;
        SizeToContent = SizeToContent.Height;
        ResizeMode = ResizeMode.CanMinimize;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        Background = Brushes.White;
        FontFamily = new FontFamily("Microsoft YaHei UI");
        FontSize = 13;
        UseLayoutRounding = true;
        SnapsToDevicePixels = true;
        TextOptions.SetTextFormattingMode(this, TextFormattingMode.Display);
        TextOptions.SetTextRenderingMode(this, TextRenderingMode.ClearType);

        var stack = new StackPanel { Margin = new Thickness(28) };
        Content = stack;
        var header = new DockPanel();
        stack.Children.Add(header);
        var drawing = Logo();
        Icon = drawing;
        var image = new Image { Source = drawing, Width = 48, Height = 48,
            Margin = new Thickness(0, 0, 16, 0), VerticalAlignment = VerticalAlignment.Center };
        DockPanel.SetDock(image, Dock.Left);
        header.Children.Add(image);
        var brand = new StackPanel();
        brand.Children.Add(Text("VideoTrans", 26, "#192A43", FontWeights.Bold));
        var subtitle = Text("本地字幕工作台", 13, "#7C8BA0");
        subtitle.Margin = new Thickness(0, 3, 0, 0);
        brand.Children.Add(subtitle);
        header.Children.Add(brand);

        status = Text("正在准备启动…", 16, "#354966");
        status.Margin = new Thickness(0, 26, 0, 16);
        stack.Children.Add(status);
        var track = new Canvas { Height = 6, Background = Brush("#EDF3FD"), ClipToBounds = true };
        var slide = new TranslateTransform();
        var segment = new Border { Width = 108, Height = 6, CornerRadius = new CornerRadius(3),
            Background = Brush("#377BF6"), RenderTransform = slide };
        track.Children.Add(segment);
        track.SizeChanged += (sender, e) => slide.BeginAnimation(TranslateTransform.XProperty,
            new DoubleAnimation(-108, track.ActualWidth, TimeSpan.FromSeconds(1.4)) {
                RepeatBehavior = RepeatBehavior.Forever });
        stack.Children.Add(track);

        // Separate measured columns: longer hints wrap without touching the elapsed time.
        var metadata = new Grid { Margin = new Thickness(0, 14, 0, 0) };
        metadata.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        metadata.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        var hint = Text(preview ? "预览模式，不会启动本地服务" : "就绪后会自动打开网页", 13, "#7C8BA0");
        hint.Margin = new Thickness(0, 0, 20, 0);
        metadata.Children.Add(hint);
        elapsed = Text("已等待 0.0 秒", 13, "#7C8BA0");
        Grid.SetColumn(elapsed, 1);
        metadata.Children.Add(elapsed);
        stack.Children.Add(metadata);
        var footer = Text(preview ? "关闭窗口可结束预览" : "关闭此提示不会中断启动或正在运行的任务", 12, "#8998AC");
        footer.Margin = new Thickness(0, 24, 0, 0);
        stack.Children.Add(footer);

        clock = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(100) };
        clock.Tick += (sender, e) => elapsed.Text = "已等待 " + waiting.Elapsed.TotalSeconds.ToString("0.0") + " 秒";
        previewClock = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2.4) };
        int sample = 0;
        string[] samples = { "正在检查 Python 环境…", "正在启动本地字幕服务…", "服务已就绪，正在打开网页…", "正在检查本地服务…" };
        previewClock.Tick += (sender, e) => status.Text = samples[(sample++) % samples.Length];
        Closed += (sender, e) => { clock.Stop(); previewClock.Stop(); };
    }

    private static SolidColorBrush Brush(string hex)
    {
        var brush = new SolidColorBrush((Color)ColorConverter.ConvertFromString(hex));
        brush.Freeze();
        return brush;
    }

    private static TextBlock Text(string text, double size, string color)
    {
        return Text(text, size, color, FontWeights.Normal);
    }

    private static TextBlock Text(string text, double size, string color, FontWeight weight)
    {
        return new TextBlock { Text = text, FontSize = size, Foreground = Brush(color),
            FontWeight = weight, TextWrapping = TextWrapping.Wrap };
    }

    private static DrawingImage Logo()
    {
        var drawing = new DrawingGroup();
        drawing.Children.Add(new GeometryDrawing(Brush("#377BF6"), null,
            new RectangleGeometry(new Rect(0, 0, 64, 64), 16, 16)));
        var pen = new Pen(Brushes.White, 5) { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round };
        drawing.Children.Add(new GeometryDrawing(null, pen,
            Geometry.Parse("M17,27 L17,37 M27,17 L27,47 M37,22 L37,42 M47,27 L47,37")));
        var image = new DrawingImage(drawing);
        image.Freeze();
        return image;
    }

    protected override void OnContentRendered(EventArgs e)
    {
        base.OnContentRendered(e);
        if (started) return;
        started = true;
        clock.Start();
        if (preview)
        {
            status.Text = "正在检查本地服务…";
            previewClock.Start();
            return;
        }
        ThreadPool.QueueUserWorkItem(_ => {
            Exception failure = null;
            try { start(message => Dispatcher.BeginInvoke(new Action(() => status.Text = message))); }
            catch (Exception error) { failure = error; }
            Dispatcher.BeginInvoke(new Action(() => {
                finished = true;
                clock.Stop();
                if (failure != null)
                {
                    ExitCode = 1;
                    MessageBox.Show(failure.Message, "VideoTrans 启动提示", MessageBoxButton.OK, MessageBoxImage.Error);
                }
                Close();
            }));
        });
    }

    protected override void OnClosing(System.ComponentModel.CancelEventArgs e)
    {
        if (!preview && !finished)
        {
            e.Cancel = true;
            Hide();
        }
        base.OnClosing(e);
    }
}
