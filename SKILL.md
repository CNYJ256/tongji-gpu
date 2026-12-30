---
name: tongji-gpu
description: 用户要求使用同济大学 AGI、同济 GPU、Tongji Notebook Lab 或 K100_AI 时使用。管理实例与免费资源、传输文件和目录、安装项目依赖、执行远端命令、查看日志和显存、重连监控、续跑作业与停机。兼容单脚本 PyTorch 训练和权重回传。普通本地任务、仅调用推理 API 或其他云平台无需使用。
---

# 同济 GPU 实例与作业

从用户项目运行本技能的 `scripts/tongji.py`。根据用户提供的项目、命令和目标路径操作。项目负责模型逻辑、数据缓存、断点、评估和报告。仅准备代码时无需登录。

## 登录

Windows PowerShell 使用 Conda 的 `torch` 环境，需 Playwright、pywin32 和 Chrome。替换技能目录，保持当前目录为用户项目。新终端重设变量。

```powershell
conda activate torch
$env:PYTHONUTF8 = '1'
$runner = Join-Path '<本 SKILL.md 所在目录>' 'scripts\tongji.py'
python -B -u $runner login --headless
```

1. 先复用当前 Windows 用户的本机加密会话。登录成功会刷新会话，后续命令也自动检查。无需询问是否授权登录或重复确认已有决定。
2. 缺少凭证、无法解密或会话过期时，给用户已替换成实际路径的 `python -B -u $runner login`，由用户在本机交互终端输入账号和隐藏的密码。默认只在终端输入，浏览器仅用于二次验证。偏好全程网页认证时改用 `python -B -u $runner login --browser-login`。只提交一次，不要在两处重复输入。勿手动关窗，等脚本保存会话后自动退出。成功后继续原任务。网络或页面错误先查原因，不反复索取密码。

允许在平台页面内使用当前会话调用同源接口。勿在聊天中索取账号、密码或令牌。勿将凭证写入命令、环境参数、日志、项目文件或上传内容。

## 选择实例

- **指定旧实例**时显式传 `--instance`，可加 `--task` 核对。只给旧任务名时先从项目记录或[工作台](https://agi.tongji.edu.cn/model-training/notebook)唯一匹配，重名才询问 ID。不要自动接管运行中的实例。
- **需要实例且未指定旧实例**时，用用户决定的新任务名传 `--task`，不自动挑选历史实例。未提供时只问名称，明确交给你取名时自行命名。新建使用免费包、“大模型 LoRA 微调（课程示例）”、K100_AI × 1。不要改选付费包。
- `login`、`status --instance $instance`、`upload --data .\input.csv` 均无需开机。查询和上传不会新建实例。项目记录写入 `.tongji-gpu/instances/<实例 ID>.json`，含任务名、实例 ID 和删除标记。在其他目录调用时传 `--workspace <项目绝对路径>`，文件参数另用实际路径。记录、项目代码和产物禁止写入技能目录。

## 选择执行方式

| 目标 | 操作 | 停机责任 |
| --- | --- | --- |
| 自动运行项目 | `run --cmd` 创建新实例，或启动指定的已停止实例。无需先开机 | 前台等待或用 `--detach` 启动本机监控，结束后尝试停机 |
| 在原目录续跑 | `resume --job` 启动原已停止实例，显式重传命令和参数，新建作业 | 同上 |
| 分步操作 | `create` 新建并开机，或 `start` 启动指定实例。用 `upload --local`、`setup`、`exec`、`download` | `exec` 前台等待。最后手动 `stop` 并复查 |
| 单文件兼容流程 | `run --script` 或 `smoke`，可自动回传权重 | 尝试停机，仅清理本次新建的测试实例 |

先检查上传范围、命令、依赖和可用配额。以下示例假定项目子目录中有相应入口和依赖文件。将 `$task`、`$instance`、`$job` 换成实际值。记录输出的实例 ID、作业 ID 和工作目录。

```powershell
python -B -u $runner run --task $task --project .\project --requirements requirements.txt --cmd 'python main.py' --timeout 7200 --detach --headless
python -B -u $runner logs --job $job --lines 50 --headless
python -B -u $runner monitor --job $job --headless
Get-Content ".tongji-gpu/watch/$job.json" -Raw | ConvertFrom-Json
```

**后台自动停机依赖提交作业的本机持续运行、联网且登录有效。** 监控中断先核对实例和作业状态，必要时在原机原项目执行 `watch --job $job --headless`，避免重复提交。作业结束后核对退出状态和实际停机结果。项目作业不会自动下载产物，已停机时须重新开机下载，再停机复查。

执行前按需阅读[操作手册](references/operations.md)，查看传输校验、环境安装、监控恢复、单脚本兼容流程及清理步骤。
