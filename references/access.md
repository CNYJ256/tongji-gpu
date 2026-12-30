# 登录与实例核对

本机需 Chrome、Playwright 和 pywin32。仅准备代码无需登录。各命令复用当前 Windows 用户的 DPAPI 加密会话 `%LOCALAPPDATA%\TongjiNotebookAgent\agi-session.bin`，不保存统一身份认证密码。允许在平台页面内用当前会话调用同源接口。不要复制会话、锁或停机权限记录。勿将凭证写入聊天、命令、环境参数、日志或项目。

仅需检查登录时运行 `python -B -u $runner login --headless --brief`。缺少会话、无法解密或登录过期时，无需再询问登录授权。给用户替换好实际脚本路径的命令，在本机交互终端二选一。

- `python -B -u $runner login` 默认在终端输入账号和隐藏的密码，浏览器仅用于二次验证。
- `python -B -u $runner login --browser-login` 全程在官方页面认证。

只提交一次，勿在两处重复输入。等脚本保存会话并自动关窗，随后继续原任务。网络或页面错误先排查原因，不反复索取密码。

`python -B -u $runner status --instance $instance --headless --brief` 无需开机，可加 `--task $task` 核对。状态不明时在[工作台](https://agi.tongji.edu.cn/model-training/notebook)核对任务名、实例 ID 和启动时间。项目 `.tongji-gpu/instances/<实例 ID>.json` 记录任务名、ID 和删除标记。从其他目录调用时传 `--workspace <项目绝对路径>`，文件参数另用实际路径。
