---
name: tongji-gpu
description: 用户要求用同济 GPU、同济大学 AGI、Tongji Notebook Lab 或同济 K100_AI 训练当前项目的模型、上传或复用训练数据、检查实例状态、取回权重时使用。适用于 PyTorch 远程训练。普通本地训练、仅调用推理 API 或其他云平台任务无需使用。
---

# 同济 GPU 训练

从当前训练项目运行本技能的 `scripts/tongji.py`。仅准备代码时无需登录。查询、上传、训练和测试分别按请求执行，只有训练或测试才占卡。

## 登录

Windows PowerShell 使用 Conda 的 `torch` 环境，需已安装 Playwright、pywin32 和 Chrome。把 `$runner` 设为本技能脚本的绝对路径。保持当前目录为用户项目，重新开终端时重设变量。

```powershell
conda activate torch
$env:PYTHONUTF8 = '1'
$runner = Join-Path '<本 SKILL.md 所在目录>' 'scripts\tongji.py'
python -B -u $runner login --headless
```

1. 运行器先检查当前 Windows 用户的本机加密会话，有效就直接登录并刷新凭证。后续命令也会自动检查。**不询问是否授权登录，不重复确认已有决定。**
2. 缺少凭证、无法解密或会话失效时，让用户在本机交互终端运行下行命令。给出已替换成实际路径的命令。账号和密码由用户在终端输入，密码隐藏，只提交一次。如有学校二次验证，由用户在官方页面完成。登录成功后继续原任务。网络或页面错误先查原因，不反复索取密码。

   ```powershell
   python -B -u $runner login
   ```

允许在平台页面内复用当前会话凭证调用同源内部接口。勿在聊天中索取账号、密码或令牌，勿把凭证输出到日志或项目文件。

## 选择实例

- **指定旧实例**时用 `--instance` 传入该 ID。仅给了旧任务名时，先用项目记录或工作台唯一匹配 ID，重名才询问具体 ID。可同时传 `--task` 核对。不要接管运行中的旧实例。
- **未指定旧实例**时，新建一个任务，课程固定为“大模型 LoRA 微调（课程示例）”。只传 `--task`，不从历史记录自动选择旧实例。新任务名由用户决定，未提供时只问名称，明确交给你取名时自行命名。
- 运行器将任务名、实例 ID 和删除状态写入当前项目 `.tongji-gpu/instances/<实例 ID>.json`。从别处调用时传 `--workspace <项目绝对路径>`。实例记录、训练代码和产物都留在用户项目，禁止写入技能目录。查询状态或单独上传不新建实例。

```powershell
python -B -u $runner status --instance $instance --headless
python -B -u $runner upload --data .\train.csv --headless
```

## 训练与验证

先检查训练入口、依赖、数据和保存逻辑。只上传必要且可分享的代码和数据，排除密钥、个人敏感信息及仓库元数据。入口为单个 UTF-8 Python 文件，用 `os.environ["TONGJI_DATA"]` 读取可选数据文件，用 `os.environ["TONGJI_OUTPUT"]` 保存最终权重。打印设备、进度和指标，正常返回。复用远端数据、多文件项目及排错见[运行细节](references/operations.md)。

以下示例按需选一条，将 `$task` 或 `$instance` 替换为实际值。测试自定义入口时给 `run` 加 `--test`。

```powershell
python -B -u $runner run --task $task --script .\train.py --data .\train.csv --headless --timeout 3600
python -B -u $runner run --instance $instance --script .\train.py --headless
python -B -u $runner smoke --task $task --headless
```

- 保持进程运行并读取日志、退出码。默认下载到项目 `artifacts/tongji-gpu/`。超过 16 MiB 时，远端训练脚本在 `~/my-files/` 分片，运行器逐片下载并校验，合并后复核大小和整文件 SHA-256。检查本地文件，用项目模型在 CPU 上加载可信权重。
- 训练结束关闭内核并停机。普通训练保留实例。`smoke` 和 `run --test` 只删除本次新建且已确认停机的测试实例，保留用户指定的旧实例。核对删除日志和项目记录。保留的实例可用 `status` 复查。
- 若启动、停机或删除状态不明，立即用任务名和 ID 核对[训练工作台](https://agi.tongji.edu.cn/model-training/notebook)，避免重复提交，及时处理本次实例并告知用户。报告指标及数据划分、本地路径、云端留存和释放结果。
