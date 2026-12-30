# 分步操作与下载

新建用 `create --task $task --headless --brief`，记下返回的实例 ID。已有实例先查状态，已停止时按需启动。例中 `main.py` 产生 `~/output/results`，按需执行。先确认[传输路径和过滤规则](transfer.md)，安装依赖前看[环境与配额](environment.md)。

```powershell
python -B -u $runner status --instance $instance --headless --brief
python -B -u $runner start --instance $instance --headless --brief
python -B -u $runner upload --instance $instance --local .\project --remote code/experiment --headless --brief
python -B -u $runner setup --instance $instance --cwd code/experiment --requirements requirements.txt --headless --brief
python -B -u $runner exec --instance $instance --cwd code/experiment --cmd 'python main.py' --timeout 7200 --headless --brief
python -B -u $runner download --instance $instance --remote output/results --local .\results --headless --brief
python -B -u $runner stop --instance $instance --headless --brief
python -B -u $runner status --instance $instance --headless --brief
```

- 文件传输、`setup` 和 `exec` 使用运行中实例。自动停机作业占用实例时不要另行安装、上传或执行。`exec` 前台等待，不能加 `--detach`，不会自动停机。中断后先查原作业再决定如何处理。
- **自动作业停机后取回产物**只需查状态、开机、下载、停机、复查。无需重跑项目。手动操作出错也要检查本次开机是否仍占用 GPU。状态为 `unknown`时到[工作台](https://agi.tongji.edu.cn/model-training/notebook)核对。
- 停机保留实例。仅在明确要求删除、已取回需要的文件且确认停止后，执行 `python -B -u $runner delete --instance $instance --task $task --headless --brief`。核对删除结果和项目记录。
