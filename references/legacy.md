# 兼容单脚本与单文件上传

本页三种旧流程均不支持 `--brief`，与项目命令分开使用，不混用 `--cmd`、`--project` 和旧版参数。以下为独立示例。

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
