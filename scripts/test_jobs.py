"""Offline tests of the embedded Linux job code, including on Windows."""

import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import jobs


def execute(code):
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        exec(code, {})
    return stream.getvalue()


class Jobs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.work = self.home / "code"
        self.work.mkdir()
        self.job = self.home / "output/.tongji-jobs/demo"
        self.job.mkdir(parents=True)
        self.status = self.job / "status.json"
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(Path, "home", return_value=self.home))
        stack.enter_context(patch("shutil.which", return_value=None))

    def test_paths_and_logs(self):
        for path in ("output", "code/../other", "code/.tongji-venv/site"):
            with self.assertRaises(ValueError):
                jobs.setup(execute, path)
        with self.assertRaises(ValueError):
            jobs.logs(execute, "../demo")
        with self.assertRaises(ValueError):
            jobs.logs(execute, "demo", 0)
        (self.job / "train.log").write_bytes(b"old\n" + "最新".encode())
        self.assertEqual(jobs.logs(execute, "demo", 1), "最新")
        self.assertEqual(jobs.inspect_job(execute, "demo")["state"], "lost")
        venv = self.work / ".tongji-venv"
        venv.mkdir()
        (venv / ".ready").write_text("env-abc/../../outside")
        with self.assertRaises(RuntimeError):
            jobs.setup(execute, "code")

    def test_reused_pid_or_zombie(self):
        stat = "7 (name) extra) " + " ".join(["S"] + ["0"] * 18 + ["123"])
        for ticks, boot, code in [("124", "boot", "S"), ("123", "old", "S"), ("123", "boot", "Z")]:
            state = json.dumps(dict(state="running", pid=7, ticks=ticks, boot=boot))
            self.status.write_text(state)
            with patch.object(Path, "read_text", side_effect=[state, stat.replace("S", code), "boot", state]
                              if boot == "old" else [state, stat.replace("S", code), state]):
                self.assertEqual(jobs.inspect_job(execute, "demo")["state"], "lost")

    def test_monitor_scopes_processes_and_vram(self):
        self.status.write_text(json.dumps(dict(state="running", pid=7, child_pid=9,
                                                ticks="123", boot="boot")))
        files = self.home / "fake"
        def write(name, value):
            file = files / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(value)

        write("proc/sys/kernel/random/boot_id", "boot")
        for pid in (7, 9, 11):
            write(f"proc/{pid}/stat", f"{pid} (train) S 1 {pid} " + "0 " * 16 + "123")
            write(f"proc/{pid}/comm", "train")
        write("dev/dri/renderD129", "")
        for card in (0, 1):
            device = f"sys/class/drm/card{card}/device"
            write(f"{device}/drm/renderD{128 + card}", "")
            write(f"{device}/mem_info_vram_used", str(3 << 20))
            write(f"{device}/mem_info_vram_total", str(8 << 20))
        def mapped(path):
            return files / path[1:] if path.startswith("/") else Path(path)
        with patch("pathlib.Path", side_effect=mapped) as factory:
            factory.home.return_value = self.home
            self.assertEqual(jobs.inspect_job(execute, "demo", True)["monitor"],
                             "PID 9 train S\ncard1 VRAM 3/8 MiB")

    def test_supervisor(self):
        request = dict(command="train", env={"KEY": "val"}, timeout=5, cwd="code")
        for result, expected in [(0, "succeeded"), (3, "failed"), (subprocess.TimeoutExpired("train", 5), "timeout")]:
            with (patch.object(Path, "cwd", return_value=self.job),
                  patch.object(Path, "read_text", side_effect=["boot", "7 (test) " + "1 " * 20]),
                  patch.object(sys, "stdin", io.StringIO(json.dumps(request))),
                  patch.object(signal, "SIGKILL", 9, create=True),
                  patch.object(os, "killpg", create=True) as kill,
                  patch("time.sleep"), patch("subprocess.Popen") as popen):
                popen.return_value.pid = 42
                popen.return_value.wait.side_effect = [result, -9]
                jobs._supervise()
                self.assertTrue(popen.call_args.kwargs["start_new_session"])
                self.assertEqual(kill.call_count, 2 if expected == "timeout" else 0)
            saved = json.loads(self.status.read_text())
            self.assertEqual(saved["state"], expected)
            self.assertEqual(saved["exit_code"], -9 if expected == "timeout" else result)

    def test_setup_isolated_and_atomic(self):
        (self.work / "req.txt").touch()
        venv = self.work / ".tongji-venv"
        marker = venv / ".ready"
        mode = "ok"
        def command(cmd, **kwargs):
            for key in ("JUPYTERHUB_API_TOKEN", "PIP_TARGET", "JPY_PARENT_PID"):
                self.assertNotIn(key, kwargs["env"])
            if "venv" in cmd:
                folder = Path(cmd[-1])
                (folder / "bin").mkdir()
                (folder / "pyvenv.cfg").write_text("test")
                (folder / "bin/python").write_text("test")
            if "pip" in cmd:
                self.assertIn("--require-virtualenv", cmd)
                self.assertNotEqual(cmd[0], sys.executable)
                if mode == "fail":
                    return subprocess.CompletedProcess(cmd, 1, b"private", b"private")
            if "-c" in cmd and "pip" not in cmd:
                self.assertIn("torch.ones", cmd[-1])
            path = "override" if mode == "override" and cmd[0] != sys.executable else "base"
            info = [path, "3.10", "2", "hip", None, "test"]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(info).encode())

        with (patch.dict(sys.modules, fcntl=MagicMock()),
              patch.dict(os.environ, JUPYTERHUB_API_TOKEN="private", PIP_TARGET="/tmp", JPY_PARENT_PID="0"),
              patch.object(os, "O_DIRECTORY", 0, create=True),
              patch.object(os, "open", return_value=99), patch.object(os, "close"),
              patch("importlib.metadata.version", return_value="2"),
              patch("subprocess.run", side_effect=command)):
            self.assertIn("GPU test", jobs.setup(execute, "code", "req.txt"))
            old = marker.read_text()
            for mode in ("fail", "override"):
                with self.assertRaises(RuntimeError) as error:
                    jobs.setup(execute, "code", "req.txt")
                self.assertNotIn("private", str(error.exception))
                self.assertEqual(marker.read_text(), old)
            mode = "ok"
            self.assertIn(old, jobs.setup(execute, "code"))
            jobs.setup(execute, "code", "req.txt")
            self.assertNotEqual(marker.read_text(), old)


if __name__ == "__main__":
    unittest.main()
