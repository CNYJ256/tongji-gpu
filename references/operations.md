# 同济 GPU 操作手册

先按[登录流程](../SKILL.md#登录)设置 PowerShell 和 `$runner`。示例中的变量和文件名需替换为项目实际值。每个命令独立执行，失败后先核对状态，避免继续执行后续变更。

## 实例与资源

- 本机用 Windows、Conda `torch`、Playwright、pywin32 和 Chrome。当前用户的会话由 DPAPI 加密，保存在 `%LOCALAPPDATA%\TongjiNotebookAgent\agi-session.bin`，不保存统一身份认证密码。勿复制会话、锁或停机权限记录。
- 新建时核对免费包、课程“大模型 LoRA 微调（课程示例）”和 K100_AI × 1。事先检查卡时、单次运行时限、CPU、主机内存、显存和存储配额，以当前工作台为准。遇到资源变更或付费提示先停止操作。HIP 环境下 PyTorch 可用 `cuda` 接口，依赖 NVIDIA 专用算子的包需另行验证。
- `~/code/` 用于项目，`~/output/` 用于产物和作业记录，均按实例管理。跨重启用这些目录，开机后复核所需文件。容器临时改动可能丢失。`~/my-files/` 跨任务共享，删除实例不会一并清理共享文件。
- 启动等待 `--start-timeout` 默认 120 秒。命令运行时限 `--timeout` 默认 1200 秒，按配额预留安装、传输、停机时间。项目命令超时后远端尝试终止命令进程组，仍需核实实例是否停止。不要让命令自行转入后台。

## 自动运行与续跑

以下两行按需选一。第一行创建新任务并上传本地项目，第二行启动指定的已停止实例并使用已有远端目录。均无需预先 `create` 或 `start`。

```powershell
python -B -u $runner run --task $task --project .\project --cmd 'python main.py' --timeout 7200 --headless
python -B -u $runner run --instance $instance --cwd code/experiment --cmd 'python main.py' --env MODE=batch --detach --headless
```

- `run --cmd` 默认工作目录为 `code/<新作业 ID>`。传 `--project` 时可用 `--cwd` 指定尚不存在的 `code/` 子目录。不传项目时不会上传文件。可加 `--requirements` 指定项目或已有工作目录中的依赖文件。
- `--cmd` 由远端 Bash 以 `pipefail` 执行，无交互输入。可重复传 `--env KEY=VALUE`。只运行可信命令，勿在参数或输出中暴露密钥。作业进程与 Notebook 内核分离。默认前台轮询，结束时尝试打印日志尾部。`--detach` 在提交后启动本机后台 `watch`，返回只表示提交和启动监控的进度。
- 原作业结束并确认实例已停止后，若需从断点继续，先确认项目支持相应入口和断点路径。下例保留原工作目录并分配**新作业 ID**。重传完整命令、参数、环境变量、超时和按需的 `--detach`。可重新指定 `--requirements`，不能改 `--cwd` 或重传 `--project`。断点读取由项目代码完成。

```powershell
python -B -u $runner resume --job $job --cmd 'python main.py --resume checkpoints/latest.pt' --env MODE=batch --timeout 7200 --headless
```

## 日志、监控与恢复

在原项目用作业 ID 查询。实例必须运行，`logs` 和 `monitor` 均为单次读取，不接管停机。

```powershell
python -B -u $runner logs --job $job --lines 50 --headless
python -B -u $runner monitor --job $job --headless
Get-Content ".tongji-gpu/jobs/$job.json" -Raw | ConvertFrom-Json
Get-Content ".tongji-gpu/watch/$job.json" -Raw | ConvertFrom-Json
```

- 本机 `jobs` 记录包含实例、任务、启动时间标记、工作目录和 `auto_stop` 等信息。远端 `~/output/.tongji-jobs/<作业 ID>/` 保存 `train.log` 和 `status.json`。`logs` 默认读最后 100 行，最多 256 KiB。`monitor` 输出 JSON，含状态、退出码以及可用的进程和显存信息。显存读数可能是设备总用量。
- 本次实测 K100_AI 时，`hyhal` 或 `hydmi` 报初始化警告的同时，仍能从 sysfs 读取显存。判断 GPU 是否可用，以 `setup` 的设备检查和实际 GPU 运算结果为准。
- 本次检查免费包工作台、创建表单、运行中实例的行操作和任务列表字段，未见可配置的作业结束自动停机选项。配额时限不能替代作业结束时的停机操作。本机关机后无法保证自动释放 GPU。
- 本机 `watch` 文件只由监控进程写入。`state` 可能为 `started`、`running`、`reconnecting`、`waiting`（等待本机实例锁）、`completed` 或 `failed`。用 `pid`、`updated_at`（Unix 秒）、`stage` 和 `error` 排查。另看 `job_state` 和 `stop_confirmed`。例如作业超时后监控可显示 `failed`，同时已确认停机。作业成功也不能单凭退出码断定已释放资源。
- 监控依赖原 Windows 用户、原机和项目记录。本机锁不能协调其他机器或平台手动操作。保持联网、登录有效并避免休眠。部分断线会有限重试。文件缺失、长期未更新或监控失败时，核对 PID、平台实例 ID、启动时间和远端作业，避免重复提交或同时启动多个监控。
- 若原自动作业仍在同一次开机中，且原监控已退出，必要时刷新登录，执行 `python -B -u $runner watch --job $job --headless` 前台重连。仅当前有停机权限的自动作业可用。发现 `lost`、状态不明、启动时间改变或权限不匹配，先查工作台、进程和产物。确认属于本次操作且应释放时才手动停机。不要改写记录绕过检查。

## 分步操作与下载

新建用 `create --task $task`，记下返回的实例 ID。已有实例先查状态，已停止时按需启动。例中 `main.py` 产生 `~/output/results`，各步骤按实际需要执行。

```powershell
python -B -u $runner status --instance $instance --headless
python -B -u $runner start --instance $instance --headless
python -B -u $runner upload --instance $instance --local .\project --remote code/experiment --headless
python -B -u $runner setup --instance $instance --cwd code/experiment --requirements requirements.txt --headless
python -B -u $runner exec --instance $instance --cwd code/experiment --cmd 'python main.py' --timeout 7200 --headless
python -B -u $runner download --instance $instance --remote output/results --local .\results --headless
python -B -u $runner stop --instance $instance --headless
python -B -u $runner status --instance $instance --headless
```

- 文件传输、`setup` 和 `exec` 使用运行中实例。自动停机作业占用实例时不要另行安装、上传或执行。`exec` 前台等待，不能加 `--detach`，不会自动停机。中断后先查原作业再决定如何处理。
- **自动作业停机后取回产物**只需查状态、开机、下载、停机、复查。无需重跑项目。手动操作出错也要检查本次开机是否仍占用 GPU。状态为“运行中或状态待确认”时到[工作台](https://agi.tongji.edu.cn/model-training/notebook)核对。
- 停机保留实例。仅在明确要求删除、已取回需要的文件且确认停止后，执行 `python -B -u $runner delete --instance $instance --task $task --headless`。核对删除结果和项目记录。

### 文件与目录

`--local` 和 `--remote` 都写到最终文件名或目录名，目录不额外套层。目标必须不存在。远端只用 `code/...`、`output/...` 或 `my-files/...`，不用绝对路径、反斜杠、`..` 或链接。可传空文件、空目录。

优先使用只含必要文件的目录。双向打包会跳过常见凭证名、版本库、作业记录、虚拟环境、缓存、链接和特殊文件。显式指定受保护路径也可能被拒绝。过滤只看路径和文件类型，上传前仍须审查内容，下载后核对所需文件。

按 4 MiB 分片，逐片和整体校验 SHA-256，目录摘要对应归档。为远端 `my-files/` 临时分片、本地缓存、归档及解包预留空间。下载中断后保持源不变，原样重试。远端重新导出，本地跨进程复用目标父目录 `.tj-<摘要>` 中校验通过的分片。上传不支持跨进程续传。

若远端挂载不支持禁止覆盖的原子重命名，运行器会独占创建目标并逐文件复制、回读校验。此时发布不是原子操作，等上传成功再使用目标。失败可能留下部分文件，为避免误删并发写入的内容，运行器会保留目标。核对后改用新路径重试。

### Python 环境

`setup` 和 `exec` 默认在 `code` 下工作。建议显式指定项目目录。`setup` 不带依赖文件时检查当前解释器、torch GPU 运算、设备及显存。指定 `--requirements` 时使用相对工作目录的路径。只安装已审查的可信依赖，pip 安装过程可执行代码。

安装使用项目内 `.tongji-venv`，可见系统包。pip 隔离运行，约束平台已有的 torch 等核心包版本。安装前后核对 torch 来源、版本与 GPU 运算，检查成功后才切换到新环境。后续在同一目录执行命令会优先用该环境的 `python`。不要直接替换系统 torch。安装失败先查版本、网络、配额及依赖冲突。重复安装会占用额外空间。

## 兼容单脚本与单文件上传

与项目命令分开使用，不混用 `--cmd`、`--project` 和旧版参数。以下为独立示例。

```powershell
python -B -u $runner upload --data .\input.csv --headless
python -B -u $runner run --task $task --script .\train.py --remote-data $file --digest $digest --out .\checkpoints --timeout 7200 --headless
python -B -u $runner run --instance $instance --script .\train.py --data .\input.csv --headless
python -B -u $runner smoke --task $task --headless
```

- `upload --data` 在开机前将非空普通文件以随机名上传到个人空间，`--upload-timeout` 默认 1800 秒。单独上传刷新列表确认存在，打印文件名和本地摘要。重复上传会生成新副本。按当前平台限制检查大小。复用时传 `--remote-data` 文件名和小写 SHA-256，开机后远端校验。省略摘要时仅记录远端摘要。
- `--script` 接受不超过 1 MiB 的独立 UTF-8 Python 文件，在远端 `~/code/` 以随机名运行，不上传本地包或自动安装依赖。按需读取 `TONGJI_DATA`，将非空文件写到 `TONGJI_OUTPUT`，正常返回以执行回传。参考 `scripts/csv_example.py`。
- 默认回传至项目 `artifacts/tongji-gpu/`。远端原件在 `~/output/`。至多 16 MiB 直接下载，更大文件在 `~/my-files/<文件主名>/` 按 8 MiB 分片并写入 `manifest.json`，需预留副本空间和分片时间。运行器校验清单、分片、总大小及整体摘要。失败先检查云端文件，避免重跑。
- `smoke` 与 `run --script ... --test` 实际占用 GPU，结束只删除本次新建且已确认停止的测试实例，指定旧实例仅停机。`scripts/verify_headless.py --task <新任务名>` 还需本机 PyTorch，会生成合成文件验证上传、复用、回传和清理。测试后核对实例和共享文件留存。
