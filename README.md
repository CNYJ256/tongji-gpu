# 同济 GPU

用 Codex 或命令行管理同济大学 AGI Notebook 实例，上传项目、安装依赖、执行和续跑作业、查看日志与显存、下载产物并停机。新建实例仅使用免费包“大模型 LoRA 微调（课程示例）”的 K100_AI × 1。

安装[技能](SKILL.md)后，可以像下面这样向 Codex 提交任务。

> 用同济 GPU 新建任务“实验一”，上传当前项目，后台运行 `python main.py`，完成后确认停机。

## 命令行快速上手

Windows 需安装 Chrome，并在 Conda 的 `torch` 环境中安装 Playwright 和 pywin32。在**待运行的项目目录**打开 PowerShell，按实际位置修改技能路径。

```powershell
conda activate torch
$env:PYTHONUTF8 = '1'
$runner = Join-Path 'D:\repos\tongji-gpu' 'scripts\tongji.py'
```

命令自动复用本机加密会话。首次登录或凭证过期时，在本机交互终端执行 `python -B -u $runner login`，等待窗口自动关闭。勿在聊天中输入凭证。

上传前排除密钥、已有产物和无关文件。替换任务名与入口命令，提交后台作业并获取精简 JSON。

```powershell
python -B -u $runner run --task '实验一' --project . --cmd 'python main.py' --timeout 7200 --detach --headless --brief
```

将返回的 `job` 填入下方。优先查看本机监控记录，实例运行期间可按需查日志。

```powershell
$job = '<作业 ID>'
Get-Content ".tongji-gpu/watch/$job.json" -Raw | ConvertFrom-Json
python -B -u $runner logs --job $job --headless --brief
```

**自动停机依赖本机持续运行、联网且登录有效。** 完成后核对 `job_state` 和 `stop_confirmed`。未确认停机时及时检查实例，避免重复提交。项目产物需另行下载。详见[操作手册](references/operations.md)。
