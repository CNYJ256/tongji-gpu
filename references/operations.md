# 运行细节

## 实例和依赖

本机 Python 环境需要 Playwright、pywin32 和本机安装的 Chrome，`scripts/verify_headless.py` 还需要 PyTorch。已在“大模型 LoRA 微调”课程实例上测试，分配 K100_AI，约 64 GiB 显存、4 核 CPU、4 GB 主机内存，预装 Python 3.10、PyTorch 2.3 和 HIP。按实际实例重新核对资源。用 `torch.cuda.is_available()`、`torch.cuda.get_device_name(0)` 确认设备。HIP 可用 PyTorch 的 `cuda` 接口，依赖 NVIDIA 专用算子的包需单独验证。避免整份大数据加载到主机内存。不要轻易替换预装的 torch。

`--remember` 复用当前 Windows 用户的 DPAPI 加密 AGI 会话，位于 `%LOCALAPPDATA%\TongjiNotebookAgent\agi-session.bin`。只在受信任设备上使用，不要复制、提交或打印会话内容。登录过期时重新用可见窗口认证。无头模式运行后台 Chrome，长任务期间保持联网、避免休眠。学校的验证码和二次确认由用户在官方页面完成。

## 文件与项目

- `upload --data` 将一个非空普通文件放入个人空间 `~/my-files/`，在开机前完成。平台显示单文件上限 5 GB。上传后刷新列表，打印复用参数。在云端训练前读取并校验 SHA-256。单独上传不校验远端内容。多次传入同一份本地数据会创建不同副本。平台支持断点续传，但脚本没有实现跨进程自动续传。
- 将日志打印的文件名和摘要带入后续命令。用 `$file` 和 `$digest` 表示实际值，文件名不能包含目录。已有远端文件缺少摘要时可省略 `--digest`，此时只记录远端摘要。
- `--script` 限 1 MiB。远端入口在 `~/code/` 中以随机名执行，没有本地工作目录和命令行参数。调用原项目时显式设置所需参数，处理正常退出，避免 `sys.exit(0)` 跳过权重回传。入口按需读取 `TONGJI_DATA`、写入 `TONGJI_OUTPUT`。脚本不会上传本地包或安装依赖。
- 多文件项目可在本机创建临时目录，按白名单打包已获授权的模块、配置、必要数据，再用独立入口读取这个压缩包。只解包可信文件到独立临时目录，验证路径、拒绝链接和越界路径，保留项目内相对布局。大数据也可单独预上传，入口从 `~/my-files/` 按已确认的文件名读取。仅在必要时调整原项目，避免上传整个仓库。
- `~/output/` 适合 checkpoint、日志和大模型权重。超过 16 MiB 的产物保留在云端，可从 Notebook 工作区另行取回。该限制只适用于整文件自动回传。避免在大模型训练时承诺已自动下载。
- 停止后 `code/`、`output/` 保留至任务被删除，`my-files/` 跨任务共享，用户自行管理。直接停止会丢失容器临时改动。不要自行删除远端任务、训练数据或旧权重。

```powershell
& $py -B -u $runner run --task $task --instance $instance --script .\train.py --remote-data $file --digest $digest --remember --headless --out .\checkpoints --timeout 7200
```

## 失败处理与测试

- 启动、上传和训练默认时限分别为 120、1800、1200 秒，以 `--start-timeout`、`--upload-timeout`、`--timeout` 调整。训练前考虑卡时和个人空间配额，账号页面曾显示单次上限 24 小时，以当前页面为准。长训练应定期保存可恢复断点。任务超时、断电、断网、平台改版、浏览器被关闭或登录过期都可能导致停机未确认。检查本次任务名、实例 ID 和启动时间。只有确定是本次启动且应该释放时才直接停止。
- 跨项目并发时，同一台机器同一实例只允许运行一个训练进程。其他请求等前次任务完成后再查状态。不要循环重试提交。
- 目录下的 `scripts/test_offline.py` 用模拟页面验证登录、加密会话、文件选择、摘要校验，不占卡。`scripts/csv_example.py` 演示了数据和权重变量的用法。运行 `smoke` 会实际占用一次 GPU，`scripts/verify_headless.py` 传入 `--task` 和 `--instance` 后，会生成并上传约 6 MiB 合成文件，分进程验证训练、回传和停机。仅在用户需要实测时运行。

