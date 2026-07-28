APP_NAME = "CodexLanBridge"
DISPLAY_NAME = "Codex内网控制桥"
DEFAULT_SLAVE_BIND_HOST = "0.0.0.0"
DEFAULT_SLAVE_PORT = 8875
DEFAULT_API_BIND_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8876
# Desktop control adds optional routed operations but does not change the
# authentication/envelope format. Keep the released v1 protocol baseline so
# 1.0 and 1.1 nodes can coexist during GUI-driven rolling updates.
PROTOCOL_VERSION = 2
DEFAULT_COMMAND_TIMEOUT_SEC = 60
BRIDGE_CAPABILITIES = ("shell_jobs_v1",)
HEARTBEAT_INTERVAL_SEC = 10
HEARTBEAT_TIMEOUT_SEC = 30
GITHUB_REPOSITORY = "asamhalshmyry9-svg/Codex-LAN-Control-Bridge"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
