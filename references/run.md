# 自动运行与续跑

以下两行按需选一。第一行创建新任务并上传本地项目，第二行启动指定的已停止实例并使用已有远端目录。均无需预先 `create` 或 `start`。

```powershell
python -B -u $runner run --task $task --project . --requirements requirements.txt --cmd 'python main.py' --timeout 7200 --detach --headless --brief
python -B -u $runner run --instance $instance --cwd code/experiment --cmd 'python main.py' --env MODE=batch --detach --headless --brief
```

- `run --cmd` 默认工作目录为 `code/<新作业 ID>`。传 `--project` 时可用 `--cwd` 指定尚不存在的 `code/` 子目录。不传项目时不会上传文件。可加 `--requirements` 指定项目或已有工作目录中的[依赖文件](environment.md)。
- `--cmd` 由远端 Bash 以 `pipefail` 执行，无交互输入。可重复传 `--env KEY=VALUE`。只运行可信命令，勿在参数或输出中暴露密钥。作业进程与 Notebook 内核分离。默认前台轮询，结束时尝试打印日志尾部。`--detach` 在提交后启动本机后台 `watch`，返回只表示提交和启动监控的进度。
- 原作业结束并确认实例已停止后，若需从断点继续，先确认项目支持相应入口和断点路径。下例保留原工作目录并分配**新作业 ID**。重传完整命令、参数、环境变量、超时和按需的 `--detach`。可重新指定 `--requirements`，不能改 `--cwd` 或重传 `--project`。断点读取由项目代码完成。

```powershell
python -B -u $runner resume --job $job --cmd 'python main.py --resume checkpoints/latest.pt' --env MODE=batch --timeout 7200 --detach --headless --brief
```

- 启动等待 `--start-timeout` 默认 120 秒。命令运行时限 `--timeout` 默认 1200 秒，按配额预留安装、传输、停机时间。项目命令超时后远端尝试终止命令进程组，仍需核实实例是否停止。不要让命令自行转入后台。

需要前台等待时省略 `--detach`。`--headless --brief` 输出紧凑 JSON，前台日志默认末尾 20 行（`--lines` 可调），至多 4096 字符。去掉 `--brief` 恢复详细输出，默认 100 行。完成或中断后按需看[监控恢复](watch.md)。产物按需[另行下载](manual.md)。
