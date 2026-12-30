"""Run Linux jobs via a short-lived Jupyter execute(code) -> stdout bridge."""

import inspect
import json
import re


def _supervise():
    import json
    import os
    from pathlib import Path
    import signal
    import subprocess
    import sys
    import time

    job = Path.cwd()
    status = dict(state="running", exit_code=None, pid=os.getpid(), started_at=time.time())

    def save():
        tmp = job / "status.tmp"
        tmp.write_text(json.dumps(status), encoding="utf8")
        tmp.replace(job / "status.json")

    def terminate():
        # Keep the leader unreaped until the last signal so its PGID cannot be reused.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(child.pid, sig)
            except ProcessLookupError:
                break
            if sig == signal.SIGTERM:
                time.sleep(2)
        return child.wait()

    child = None
    try:
        request = json.load(sys.stdin)
        status.update(job_id=job.name, cwd=request["cwd"], timeout=request["timeout"],
                      boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                      ticks=Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        env.update(request["env"])
        child = subprocess.Popen(["/bin/bash", "-o", "pipefail", "-c", request["command"]],
                                 env=env, cwd=Path.home() / request["cwd"],
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        status.update(child_pid=child.pid)
        save()
        try:
            code = child.wait(timeout=request["timeout"])
            status.update(state="failed" if code else "succeeded", exit_code=code)
        except subprocess.TimeoutExpired:
            status.update(state="timeout", exit_code=terminate())
    except BaseException as error:
        status.update(state="failed", error=type(error).__name__)
        if child is not None and child.returncode is None:
            status.update(exit_code=terminate())
    finally:
        status.update(finished_at=time.time())
        save()


def _remote(action, args):
    import json
    import os
    from pathlib import Path
    import shutil
    import subprocess
    import sys
    import time

    home = Path.home()
    root = home / "output/.tongji-jobs"

    # Keep platform GPU/runtime variables, but never pass notebook credentials
    # or pip destination overrides to installers or detached processes.
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("JUPYTER", "JPY_", "IPYTHON", "PIP_", "BASH_FUNC_"))
           and not any(word in k.upper() for word in ("TOKEN", "PASSWORD", "SECRET", "API_KEY"))
           and k not in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "BASH_ENV", "ENV")}
    env["PIP_CONFIG_FILE"] = os.devnull
    env["PYTHONNOUSERSITE"] = "1"  # Match the isolated interpreter used by the GPU probe.

    def monitor():
        rows = []
        visible = {node.name for node in Path("/dev/dri").glob("renderD*")}
        for device in sorted(Path("/sys/class/drm").glob("card[0-9]*/device")):
            try:
                if visible and not any(node.name in visible for node in (device / "drm").glob("renderD*")):
                    continue
                used, total = (int((device / ("mem_info_vram_" + key)).read_text())
                               for key in ("used", "total"))
                rows.append(f"{device.parent.name} VRAM {used >> 20}/{total >> 20} MiB")
            except (OSError, ValueError):
                continue
        if rows:
            return "\n".join(rows)
        for cmd in (["hy-smi"], ["rocm-smi", "--showmeminfo", "vram"], ["nvidia-smi"]):
            if shutil.which(cmd[0]):
                try:
                    p = subprocess.run(cmd, capture_output=True, timeout=5, env=env)
                    if not p.returncode and p.stdout:
                        return p.stdout.decode(errors="replace")[:4096].strip()
                except (OSError, subprocess.TimeoutExpired):
                    continue
        return "VRAM unavailable"

    if action in ("setup", "launch"):
        cwd = Path(args["cwd"])
        if cwd.is_absolute() or cwd.parts[:1] != ("code",) or ".." in cwd.parts:
            raise ValueError("工作目录应为 code/ 下的相对路径")
        work = (home / "code").resolve().joinpath(*cwd.parts[1:])
        if work.resolve() != work or ".tongji-venv" in cwd.parts:
            raise ValueError("无效工作目录")
        if action == "launch":
            work.mkdir(parents=True, exist_ok=True)
        if not work.is_dir():
            raise FileNotFoundError(work)
        venv = work / ".tongji-venv"
        if venv.is_symlink():
            raise ValueError("环境目录不能是符号链接")
        ready = venv / ".ready"
        if ready.is_symlink():
            raise ValueError("环境标记不能是符号链接")

        def current():
            if not venv.exists():
                return Path(sys.executable)
            if ready.is_file():
                # Empty marker is the original, single-environment layout.
                name = ready.read_text().strip()
                folder = venv / name
                if not name or (name.startswith("env-") and Path(name).name == name):
                    if (not folder.is_symlink() and not (folder / "bin").is_symlink()
                            and (folder / "pyvenv.cfg").is_file() and (folder / "bin/python").is_file()):
                        return folder / "bin/python"
            raise RuntimeError("项目虚拟环境未就绪，请重新安装依赖")

    if action == "setup":
        def run(step, command, timeout, directory):
            try:
                result = subprocess.run(command, env=env, cwd=directory, capture_output=True,
                                        stdin=subprocess.DEVNULL, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"{step} 超时") from None
            if result.returncode:
                raise RuntimeError(f"{step} 失败，退出码 {result.returncode}")
            return result.stdout

        def probe(executable):
            script = """
import json, sys, torch
if not torch.cuda.is_available() or (torch.ones(1, device="cuda") + 1).item() != 2:
    raise RuntimeError("GPU unavailable")
print(json.dumps([torch.__file__, sys.version.split()[0], torch.__version__,
                  torch.version.hip, torch.version.cuda, torch.cuda.get_device_name(0)]))
"""
            raw = run("torch GPU 运算检查", [str(executable), "-I", "-c", script], 90, home)
            return json.loads(raw.splitlines()[-1])

        req = args["requirements"]
        if req:
            import fcntl
            import importlib.metadata as metadata
            import tempfile
            path = (work / req).resolve(strict=True)
            if not path.is_relative_to(work) or not path.is_file():
                raise ValueError("依赖文件须在项目目录中")
            venv.mkdir(mode=0o700, exist_ok=True)
            lock = os.open(venv, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                base = probe(sys.executable)
                folder = Path(tempfile.mkdtemp(prefix="env-", dir=venv))
                active = folder / "bin/python"
                constraints = folder / "constraints.txt"
                packages = []
                for name in ("torch", "torchvision", "torchaudio", "triton", "pytorch-triton-rocm"):
                    try:
                        packages.append(name + "==" + metadata.version(name))
                    except metadata.PackageNotFoundError:
                        continue
                constraints.write_text("\n".join(packages) + "\n")
                run("venv", [sys.executable, "-I", "-m", "venv", "--system-site-packages",
                             str(folder)], 180, home)
                run("pip", [str(active), "-I", "-m", "pip", "--isolated", "--require-virtualenv",
                            "install", "--no-input", "--disable-pip-version-check",
                            "-c", str(constraints), "-r", str(path)], 900, work)
                info = probe(active)
                if info != base:
                    raise RuntimeError("依赖覆盖了平台 torch 或 GPU 运行环境")
                marker = folder / ".ready"
                marker.write_text(folder.name)
                marker.replace(ready)
            finally:
                os.close(lock)
        else:
            active = current()
            info = probe(active)
        _, version, torch, hip, cuda, gpu = info
        return f"{active}\nPython {version} torch {torch} HIP {hip} CUDA {cuda} GPU {gpu}\n" + monitor()

    job = root / args["job_id"]
    if root.is_symlink() or job.is_symlink():
        raise ValueError("作业目录不能是符号链接")
    status = job / "status.json"
    log = job / "train.log"
    if action == "launch":
        python = current()
        if venv.exists():
            args["env"]["VIRTUAL_ENV"] = str(python.parent.parent)
            args["env"]["PATH"] = str(python.parent) + os.pathsep + args["env"].get("PATH", env["PATH"])
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        job.mkdir(mode=0o700)  # Atomic reservation, including across concurrent kernels.
        worker = args.pop("worker")
        with log.open("xb") as output:
            p = subprocess.Popen([sys.executable, "-I", "-c", worker], cwd=job, env=env,
                                 stdin=subprocess.PIPE, stdout=output,
                                 stderr=subprocess.STDOUT, start_new_session=True)
            with p.stdin:
                p.stdin.write(json.dumps(args).encode())
        end = time.monotonic() + 10
        while not status.is_file() and p.poll() is None and time.monotonic() < end:
            time.sleep(.05)
        if not status.is_file():
            raise RuntimeError("作业启动状态未知，请按原 ID 查询")

    if action == "logs":
        limit = args.get("limit")
        # UTF-8 takes at most four bytes per character, including CRLF
        # normalized to a single newline. Leave room for a trailing newline.
        budget = 256 * 1024
        if limit:
            budget = min(budget, 4 * limit + 2)
        with log.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - budget))
            lines = stream.read(budget).decode(errors="replace").splitlines()
        tail = "\n".join(lines[-args["lines"]:])
        if limit:
            return dict(logs=tail[-limit:], truncated=(
                size > budget or len(lines) > args["lines"] or len(tail) > limit))
        return tail

    def read():
        return json.loads(status.read_text())

    if not status.exists():
        return dict(job_id=job.name, state="lost", exit_code=None, error="missing status")
    state = read()
    if state["state"] == "running":
        try:
            fields = Path(f"/proc/{state['pid']}/stat").read_text().rsplit(")", 1)[1].split()
            alive = (fields[0] != "Z" and fields[19] == state["ticks"] and
                     Path("/proc/sys/kernel/random/boot_id").read_text().strip() == state["boot"])
        except FileNotFoundError:
            alive = False
        if not alive:
            state = read()  # The supervisor might have finished during the check.
            if state["state"] == "running":
                state.update(state="lost", error="supervisor disappeared")
    if args.get("monitor"):
        rows = []
        if state["state"] == "running":
            # Report the command's process group only. Avoid arguments, which
            # can contain credentials, and ignore processes exiting mid-read.
            for proc in Path("/proc").glob("[0-9]*"):
                try:
                    stat = (proc / "stat").read_bytes().rsplit(b")", 1)[1].split()
                    if int(stat[2]) == state["child_pid"]:
                        name = (proc / "comm").read_text(errors="replace").strip()
                        rows.append(f"PID {proc.name} {name} {stat[0].decode()}")
                except (OSError, ValueError, IndexError):
                    continue
        state["monitor"] = "\n".join(rows[:32] + [monitor()])
    return state


def _call(execute, action, **args):
    if action != "setup" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", args["job_id"]):
        raise ValueError("无效作业 ID")
    source = inspect.getsource(_remote)
    payload = json.dumps(args, allow_nan=False)
    code = f"import json\n{source}\nprint(json.dumps(_remote({action!r}, json.loads({payload!r})), ensure_ascii=False))"
    return json.loads(execute(code))


def launch(execute, job_id, command, cwd, env, timeout):
    """Resume by passing a new ID, the original cwd and an explicit resume command."""
    if not command.strip() or timeout <= 0:
        raise ValueError("命令不能为空，超时须为正数")
    return _call(execute, "launch", job_id=job_id, command=command, cwd=cwd,
                 env=env, timeout=timeout, worker=inspect.getsource(_supervise) + "\n_supervise()")


def inspect_job(execute, job_id, monitor=False):
    return _call(execute, "inspect", job_id=job_id, monitor=monitor)


def logs(execute, job_id, lines=100, limit=None):
    """With a character limit, return logs and truncation status together."""
    if lines < 1 or (limit is not None and limit < 1):
        raise ValueError("日志行数和字符上限须为正数")
    return _call(execute, "logs", job_id=job_id, lines=lines, limit=limit)


def setup(execute, cwd, requirements=None):
    """Optionally install a requirements file relative to cwd."""
    return _call(execute, "setup", cwd=cwd, requirements=requirements)
