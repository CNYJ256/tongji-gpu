# 同济 GPU 命令索引

按[技能入口](../SKILL.md)设置 `$runner`，只读当前任务对应主题。将变量和路径换成实际值。

| 需求 | 命令 |
| --- | --- |
| [登录或核对实例](access.md) | `login`、`status` |
| [自动运行或续跑](run.md) | `run --cmd`、`resume` |
| [进度或监控异常](watch.md) | `monitor`、`logs`、`watch` |
| [手动管理](manual.md)、[文件传输](transfer.md)、[环境和配额](environment.md) | `create`、`start`、`upload --local`、`setup`、`exec`、`download`、`stop`、`delete` |
| [兼容旧流程](legacy.md) | `upload --data`、`run --script`、`smoke` |

除旧流程外，优先用 `--headless --brief` 输出紧凑 JSON。`--brief` 必须搭配 `--headless`。需要详细输出时去掉 `--brief`。命令失败先核对当前状态，勿盲目重试。
