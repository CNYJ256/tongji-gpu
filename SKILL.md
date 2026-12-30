---
name: tongji-gpu
description: 用户指定同济 GPU、同济大学 AGI、Tongji Notebook Lab 或 K100_AI 时，管理实例、传输项目、安装依赖、执行和监控作业、续跑、下载及停机。兼容单脚本训练。
---

# 同济 GPU

在用户项目用 Windows PowerShell。核对命令、依赖与配额。上传前审查目录，排除产物、凭证和无关文件，必要时缩小 `--project` 范围。记录与产物留在项目，禁止写入技能目录。

- 新建用用户决定的 `--task`，未给只问名称，授权代取才自行命名。限免费包“大模型 LoRA 微调（课程示例）”K100_AI × 1。
- 指定旧实例改用 `--instance`，只给旧名称先查 `.tongji-gpu/instances/` 或工作台，重名问 ID。勿自动挑选旧实例或接管运行中实例。

替换路径和参数。Agent 优先一次提交，自动复用本机加密会话，无需预跑登录、帮助或开机。`run` 自动新建或启动指定的已停止实例。CLI 默认前台。

```powershell
conda activate torch
$env:PYTHONUTF8 = '1'
$runner = Join-Path '<技能目录>' 'scripts\tongji.py'
python -B -u $runner run --task $task --project . --cmd 'python main.py' --timeout 7200 --detach --headless --brief
```

记下实例和作业 ID。后台返回仅表示提交。保持本机运行、联网和登录有效，本机监控在作业结束时尝试停机。预计完成时读本地状态，核对 `job_state` 和 `stop_confirmed`，避免远端轮询。

```powershell
Get-Content ".tongji-gpu/watch/$job.json" -Raw
```

项目产物不自动下载，按需取回。会话失效时请用户在本机终端执行 `login`，见[登录说明](references/access.md)，勿在聊天中输入凭证。异常先核对，勿重复提交。

按需查阅[参数与续跑](references/run.md)、[监控恢复](references/watch.md)、[分步执行与下载](references/manual.md)、[单脚本](references/legacy.md)或[命令索引](references/operations.md)。
