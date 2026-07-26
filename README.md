# Codex 内网控制桥

`Codex 内网控制桥` 是面向 Windows 的个人局域网控制工具。应用保留“主机”和“从机”的组网称呼，网络内每台设备都具备控制能力：从机上的 Codex 可以控制主机、自己和其他从机。

当前版本：`1.1.0`

## 主要能力

- 任意设备控制：主机负责协调路由，所有已加入设备都可通过本机 Skill API 操作网络内任意目标。
- 配置自动保存：主机启动成功或从机连接成功后保存配置，下次启动自动应用。
- 无限自动重连：从机断线后每 3 秒重试，直到重新连接或用户主动停止。
- 开机自启：通过“设置 → 开机自启”写入当前用户启动项，自启时直接进入托盘。
- 托盘运行：关闭主窗口会隐藏到托盘，右键托盘可打开窗口、检查更新或退出。
- GitHub 更新：启动时检查 Release；新版本可选择“更新”“稍后”或“跳过此版本”。
- Codex Skill：提供目标发现、PowerShell、文件读写、目录同步和日志检索命令。
- GuGu Computer Use：通过桥原生协议枚举和激活窗口、截图、发送鼠标键盘与 Unicode 文本，并支持有界批量输入，不依赖 Codex 原生 Computer Use 登录态。
- 远程可用性守卫：GUI 可长期启用防自动锁屏和自动睡眠；Codex 远控计划自动使用临时租约。主动 `Win+L`、手动睡眠和关闭物理显示器保持有效。

## 快速使用

1. 在一台设备打开“主机模式”，设置组网密码并启动主机。
2. 在其他设备打开“从机模式”，填写主机 IP、端口和相同密码，然后连接。
3. 在每台需要运行 Codex 的设备执行 `scripts\install_skill.ps1`。
4. 使用 Skill 的 `targets` 查看设备 ID，再用 `ps`、`read`、`write`、`push`、`pull` 等命令操作目标。

默认组网端口为 `8875`，监听局域网地址；本地 Skill API 端口为 `8876`，只监听 `127.0.0.1`。

## 更新策略

- 更新：下载 GitHub Release 中的 `CodexLanBridge-windows-x64.zip`，退出当前进程后原地替换并启动新版本。
- 稍后：保留提示，下次启动继续询问。
- 跳过此版本：记录当前 Release 版本号，后续版本发布时恢复提示。
- 手动检查：打开“关于 → 检查更新”，或在关于窗口点击“检查更新”。手动检查可更新先前跳过的版本。

## 配置与隔离

配置目录为 `%APPDATA%\CodexLanBridge`，与旧版 `%APPDATA%\CodexPcBridge` 完全分离。新协议版本为 `2`，默认端口也使用独立的 `8875` 和 `8876`，可以与旧应用并存。

从机配置包含自动重连所需的组网密码，保存在当前 Windows 用户的配置目录中。组网密码用于阻止未加入的设备接入；进入同一组网的设备均视为用户本人授权的局域网设备，具备等同控制权限。

## 开发运行

```powershell
py -m pip install -e '.[dev,build]'
py -m codex_lan_bridge
```

运行测试：

```powershell
$env:QT_QPA_PLATFORM='offscreen'
py -m pytest -q
```

构建 Windows 便携包：

```powershell
.\scripts\build_windows.ps1
```

输出目录：

- `dist\CodexLanBridge\CodexLanBridge.exe`
- `release\CodexLanBridge-windows-x64.zip`
- `release\SHA256SUMS.txt`

更完整的操作说明见 [docs/使用文档.md](docs/使用文档.md)，开发状态见 [docs/开发进度.md](docs/开发进度.md)。
