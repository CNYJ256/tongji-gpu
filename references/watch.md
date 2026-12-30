# 日志、监控与恢复

优先读本地文件，勿反复开浏览器轮询。需要进程和显存时查一次 `monitor`，需要输出时查一次 `logs`。实例必须运行，`logs` 和 `monitor` 均为单次读取，不接管停机。

```powershell
Get-Content ".tongji-gpu/watch/$job.json" -Raw | ConvertFrom-Json
Get-Content ".tongji-gpu/jobs/$job.json" -Raw | ConvertFrom-Json
python -B -u $runner monitor --job $job --headless --brief
python -B -u $runner logs --job $job --lines 10 --headless --brief
```

- 本机 `jobs` 记录包含实例、任务、启动时间标记、工作目录和 `auto_stop` 等信息。远端 `~/output/.tongji-jobs/<作业 ID>/` 保存 `train.log` 和 `status.json`。`logs` 从末尾最多 256 KiB 中读取，`--brief` 默认 20 行、至多 4096 字符，`truncated` 标记截断。去掉 `--brief` 默认 100 行。`logs` 和 `--brief` 前台作业可用 `--lines` 调整行数。`monitor` 输出 JSON，含状态、退出码以及可用的进程和显存信息。显存读数可能是设备总用量。
- 本次实测 K100_AI 时，`hyhal` 或 `hydmi` 报初始化警告的同时，仍能从 sysfs 读取显存。判断 GPU 是否可用，以 `setup` 的设备检查和实际 GPU 运算结果为准。
- 本次检查免费包工作台、创建表单、运行中实例的行操作和任务列表字段，未见可配置的作业结束自动停机选项。配额时限不能替代作业结束时的停机操作。本机关机后无法保证自动释放 GPU。
- 本机 `watch` 文件只由监控进程写入。`state` 可能为 `started`、`running`、`reconnecting`、`waiting`（等待本机实例锁）、`completed` 或 `failed`。用 `pid`、`updated_at`（Unix 秒）、`stage` 和 `error` 排查。另看 `job_state` 和 `stop_confirmed`。例如作业超时后监控可显示 `failed`，同时已确认停机。作业成功也不能单凭退出码断定已释放资源。
- 监控依赖原 Windows 用户、原机和项目记录。本机锁不能协调其他机器或平台手动操作。保持联网、登录有效并避免休眠。部分断线会有限重试。文件缺失、长期未更新或监控失败时，核对 PID、平台实例 ID、启动时间和远端作业，避免重复提交或同时启动多个监控。
- 若原自动作业仍在同一次开机中，且原监控已退出，必要时刷新登录，执行 `python -B -u $runner watch --job $job --headless --brief` 前台重连。仅当前有停机权限的自动作业可用。发现 `lost`、状态不明、启动时间改变或权限不匹配，先查工作台、进程和产物。确认属于本次操作且应释放时才手动停机。不要改写记录绕过检查。
