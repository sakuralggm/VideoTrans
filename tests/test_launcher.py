"""Exercise the compiled Windows launcher against an isolated real backend."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt" and (ROOT / "VideoTrans.exe").is_file(),
                     "Build VideoTrans.exe on Windows first")
class LauncherIntegrationTests(unittest.TestCase):
    def test_cold_concurrent_launch_and_running_service_reuse(self):
        # No production data, credentials, browser opening, or cloud submissions.
        with tempfile.TemporaryDirectory(prefix="videotrans-launcher-") as temporary:
            base = Path(temporary) / "中文 软件 & 测试's"
            base.mkdir()
            for name in ("VideoTrans.exe", "app.py", "media.py", "picker.py", "credentials.py",
                         "upload_cache.py", "audio_extract.py"):
                shutil.copy2(ROOT / name, base / name)
            shutil.copytree(ROOT / "static", base / "static")
            (base / "app.py").rename(base / "backend.py")
            (base / "app.py").write_text(
                "import os,runpy\nfrom pathlib import Path\n"
                "Path(__file__).with_name('server.pid').write_text(str(os.getpid()))\n"
                "runpy.run_path(str(Path(__file__).with_name('backend.py')),run_name='__main__')\n",
                encoding="utf-8")
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            url = f"http://127.0.0.1:{port}"
            data = base / "隔离 数据"
            command = [str(base / "VideoTrans.exe"), "--no-browser", "--port", str(port),
                       "--data-dir", str(data) + "\\"]
            environment = {**os.environ, "VIDEOTRANS_PYTHON": sys.executable}

            def launch():
                return subprocess.run(command, cwd=temporary, env=environment, timeout=40).returncode

            def read(route):
                with urlopen(url + route, timeout=3) as response:
                    return json.load(response)

            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    results = list(pool.map(lambda _: launch(), range(3)))
                self.assertEqual(results, [0, 0, 0])
                self.assertEqual(read("/api/health")["app"], "VideoTrans")
                bootstrap = read("/api/bootstrap")
                self.assertEqual(bootstrap["tasks"], [])
                self.assertEqual(Path(bootstrap["app_dir"]), base)
                log = data / "startup.log"
                stamp = log.stat().st_mtime_ns
                self.assertIn("VideoTrans ready:", log.read_text(encoding="utf-8"))
                self.assertEqual(launch(), 0)
                self.assertEqual(read("/api/bootstrap")["token"], bootstrap["token"])
                self.assertEqual(log.stat().st_mtime_ns, stamp)
            finally:
                try:
                    token = read("/api/bootstrap")["token"]
                    request = Request(url + "/api/shutdown", data=b"{}", headers={
                        "Content-Type": "application/json", "X-VideoTrans-Token": token})
                    with urlopen(request, timeout=3) as response:
                        self.assertTrue(json.load(response)["ok"])
                except OSError:
                    pass
                # Wait for this test server only; never terminate the production service.
                for _ in range(40):
                    try:
                        read("/api/health")
                    except OSError:
                        break
                    time.sleep(.1)
                else:
                    pid_file = base / "server.pid"
                    if pid_file.exists():
                        os.kill(int(pid_file.read_text()), 15)
                    self.fail("Isolated backend did not shut down")
                time.sleep(.2)


if __name__ == "__main__":
    unittest.main()
