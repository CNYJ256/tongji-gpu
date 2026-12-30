---
name: tongji-gpu
description: 用户要求用同济 GPU、同济大学 AGI、Tongji Notebook Lab 或同济 K100_AI 训练当前项目的模型、上传或复用训练数据、检查实例状态、取回权重时使用。适用于 PyTorch 远程训练。普通本地训练、仅调用推理 API 或其他云平台任务无需使用。
---

# 同济 GPU 训练

以当前项目为工作目录。使用本技能目录下的 `scripts/tongji.py`，不要依赖其他项目、聊天记录或旧版下载包。先辨认用户要查询、上传、准备代码还是实际训练。按请求执行到对应步骤。

## 从当前项目运行

以下命令在 Windows PowerShell 中执行，各次命令在同一项目目录执行，重新开 shell 时重设变量。先激活当前项目的 Python 环境（例如 `conda activate <环境名>`），该环境需要安装 Playwright 和 pywin32，本机需安装 Chrome。把尖括号内容换成实际值：本 SKILL.md 所在目录，以及训练工作台任务列表中的任务名和实例 ID。

```powershell
$py = 'python'
$runner = Join-Path '<本 SKILL.md 所在目录>' 'scripts\tongji.py'
$env:PYTHONUTF8 = '1'
$task = '<任务名>'
$instance = '<实例 ID>'
& $py -B -u $runner status --task $task --instance $instance --remember --headless
```

- 查状态时运行到此即可。需要登录时，运行 `& $py -B -u $runner status --task $task --instance $instance --remember --login-timeout 900`，保持进程运行，提示用户在弹出的同济统一认证窗口扫码。等进程正常退出再复查无头状态。不要索要聊天中的账号密码、验证码、Cookie 或 Token。仅用户本人在自己的交互终端可选择 `--ask-login`。
- 每条命令都必须传入用户自己的 `--task` 和 `--instance`。找不到任务或已有任务在运行时先查清状态，避免重复启动、接管或停止别人的训练。
- 只有用户要求实际训练或测试时才使用占卡命令。先检查项目的训练入口、依赖、数据和保存逻辑。仅上传用户授权放到同济平台的必要代码和数据，排除密钥、.env、个人敏感信息、受限资料、代码仓库元数据等。不能判断上传范围时，先完成本地准备，再澄清具体文件。

## 适配并执行训练

优先复用项目原有的训练流程和评估指标。识别本地相对路径和依赖。运行器只上传一个 UTF-8 Python 入口和可选的一个数据文件。多文件项目、已有远端数据、超时参数和故障处理见 [运行细节](references/operations.md)。

- 让入口通过 `os.environ["TONGJI_DATA"]` 读取数据文件绝对路径，通过 `os.environ["TONGJI_OUTPUT"]` 保存最终权重文件。无数据参数时前者不存在。确保使用加速卡并记录设备、样本数、进度和关键指标。任务结束前正常返回。
- 在项目中确定实际路径后，选择下列命令之一。只上传时不启动 GPU。已有可用远端数据时优先使用 `--remote-data` 和 `--digest`。记录随机云端文件名与摘要供后续复用。
- 明确本地输出位置，默认是当前工作目录的 `artifacts/tongji-gpu/`。不要把项目结果写回技能目录。

```powershell
& $py -B -u $runner upload --task $task --instance $instance --data .\train.csv --remember --headless
& $py -B -u $runner run --task $task --instance $instance --script .\train.py --data .\train.csv --remember --headless --timeout 3600
```

等待命令完成并读取退出码。用支持长任务的进程会话持续接收日志，避免因工具超时终止训练。失败时先检查上传记录和实例状态，避免重复耗卡。不要把登录信息写入项目日志。

## 验收和释放

- `run` 和 `smoke` 会在退出时尝试关闭内核并直接停止此次启动的实例。再次执行无头 `status`，确认显示“已停止”。若停机未确认，立即告知用户，核实是否为本次实例后通过[训练工作台](https://agi.tongji.edu.cn/model-training/notebook)处理。不要把进程退出当作显卡已释放。
- 自动回传上限为 16 MiB。核实日志中的校验结果与本地文件，按项目模型定义在 CPU 上验证可信权重。若只保存在云端，报告实际远端路径并明确尚未下载。报告训练指标及对应数据划分、输出位置、云端留存和最终停机状态。

