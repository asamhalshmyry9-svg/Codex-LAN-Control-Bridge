# 更新日志

## 1.2.3 - 2026-08-08

- 指定 HWND 的窗口截图默认临时置顶，等待窗口重绘后抓屏，并在成功或失败时恢复原置顶状态。
- 新增 `--no-topmost` 和 `--topmost-settle-ms`，允许显式保留当前 Z 序或调整重绘等待时间。
- 桌面能力列表新增 `temporary-topmost-window`，截图元数据记录置顶应用与恢复结果。

## 1.2.2 - 2026-08-04

- 新增 `user_session_start_v1` 能力，通过 `CreateProcessAsUserW` 在当前登录用户的桌面会话中启动 PowerShell，支持主桥和影子桥以 PowerShell 方式互相启动。
- CLI 的 `ps`、`ps64`、`ps-file` 和 `ps-stdin` 新增 `--user-session`，目标不支持时拒绝降级。
- 同一源码支持 `CodexLanBridge` 和 `CodexShadowBridge` 变体，分别隔离配置目录、端口、更新包和版本标识。

## 1.2.1 - 2026-07-28

- 手动检查更新时立即前置主窗口并显示检查进度，网络延迟或失败不再表现为按钮无响应。
- 合并并发检查请求，检查完成后可靠关闭进度窗口并明确显示结果。

## 1.2.0 - 2026-07-28

- 使用 Windows Job Object 托管远程 PowerShell 及其全部子进程。
- 新增 execution ID、异步启动、状态查询、主动取消和 `shell_jobs_v1` 能力协商。
- 超时、取消、HTTP 断连、节点断连、桥退出和父进程退出均执行有界清理并返回验证结果。
- 默认限制单次 Job 聚合内存 2 GiB、活动进程 64 个、捕获输出 16 MiB。
- `ps-file`、`ps-stdin` 和 `ps64` 不再创建第二层 PowerShell。
- 移除 Skill CLI 的桥远程自更新入口，保留人类操作的 GUI 更新流程。
- 修复目录校验中的全量文件对象缓存，改为流式计数和哈希。
- 完成 GuGu 桌面控制的窗口身份绑定、截图防陈旧、防误点、按键释放和真实 GUI E2E。
- 完成 GitHub Issue #1：内置更新显示下载进度、速度与分阶段状态，强制校验 SHA-256，并在独立可见安装窗口中执行备份、安装、失败回滚和重启。
