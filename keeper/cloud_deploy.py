# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""「部署到我的云服务器」：本地 keeper 通过 SSH 初始化云端控制面。

流程全部跑在用户自己的服务器上：
1. 连接 SSH（私钥文件或本机默认密钥）；
2. 必要时安装 git / Docker；
3. 把 keeper 代码拉到 ``/opt/keeper-cloud``（保留已有 ``.env``）；
4. 首次部署生成 Token 与数据库 / RabbitMQ 密码写入 ``deploy/cloud/.env``，
   已有部署沿用原 Token；
5. ``docker compose build`` + ``up -d``；
6. 本地探测 ``/healthz`` 并用 Token 鉴权，通过后把云端地址与 Token 写入
   ``~/.keeper/cloud.json``。

Token 不会出现在任务日志或接口返回里；未传私钥时使用本机 ssh 默认密钥。
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from keeper.cloud_client import CloudClient
from keeper.process_kill import kill_process_tree
from keeper.subprocess_flags import hidden_window_kwargs

DEFAULT_REPO_URL = "https://github.com/Ringo0115/project-keeper.git"
# 界面里「云端模型配置」所在分支；并入 main 后把默认值改成 main。
DEFAULT_BRANCH = "feat/worktree-state-restore"
DEFAULT_PYPI_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
DEFAULT_TARGET_DIR = "/opt/keeper-cloud"
DEFAULT_SSH_USER = "ubuntu"
DEFAULT_SSH_PORT = 22
DEFAULT_API_PORT = 80
MAX_LOGS = 600
MAX_PRIVATE_KEY_BYTES = 64 * 1024

_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-:]*[A-Za-z0-9\]])?$")
_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/\-]*$")


class DeployError(Exception):
    """部署请求校验或执行失败；``status_code`` 供本地路由映射 HTTP 状态。"""

    def __init__(self, code: str, message: str, *, status_code: int = 400):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(f"{code}: {message}")


@dataclass
class DeployJob:
    id: str
    state: str = "running"  # running / succeeded / failed
    logs: list[str] = field(default_factory=list)
    error: str = ""
    error_code: str = ""
    base_url: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None


_JOBS: dict[str, DeployJob] = {}
_LOCK = threading.Lock()
_ACTIVE_ID: str | None = None


# ------------------------------------------------------------------ validation


def _int_field(payload: Mapping[str, Any], name: str, default: int) -> int:
    raw = payload.get(name, default)
    if isinstance(raw, bool):
        raise DeployError("DEPLOY_VALIDATION_ERROR", f"{name} must be an integer")
    if raw is None or raw == "":
        return default
    if isinstance(raw, str):
        try:
            raw = int(raw.strip())
        except ValueError as exc:
            raise DeployError(
                "DEPLOY_VALIDATION_ERROR", f"{name} must be an integer"
            ) from exc
    if not isinstance(raw, int):
        raise DeployError("DEPLOY_VALIDATION_ERROR", f"{name} must be an integer")
    if not 1 <= raw <= 65535:
        raise DeployError(
            "DEPLOY_VALIDATION_ERROR", f"{name} must be between 1 and 65535"
        )
    return raw


def _str_field(payload: Mapping[str, Any], name: str, default: str = "") -> str:
    raw = payload.get(name, default)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise DeployError("DEPLOY_VALIDATION_ERROR", f"{name} must be a string")
    return raw.strip()


def _validate_http_url(value: str, name: str) -> str:
    if not value:
        return ""
    if len(value) > 500 or any(ch.isspace() for ch in value):
        raise DeployError("DEPLOY_VALIDATION_ERROR", f"{name} is not a valid URL")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise DeployError(
            "DEPLOY_VALIDATION_ERROR", f"{name} must be an http(s) URL"
        )
    return value.rstrip("/")


def validate_deploy_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise DeployError("DEPLOY_VALIDATION_ERROR", "body must be an object")

    host = _str_field(payload, "host")
    if not host:
        raise DeployError("DEPLOY_VALIDATION_ERROR", "host is required")
    if len(host) > 255 or not _HOST_RE.fullmatch(host):
        raise DeployError("DEPLOY_VALIDATION_ERROR", "host is not valid")

    user = _str_field(payload, "user", DEFAULT_SSH_USER) or DEFAULT_SSH_USER
    if len(user) > 64 or not _USER_RE.fullmatch(user):
        raise DeployError("DEPLOY_VALIDATION_ERROR", "user is not valid")

    port = _int_field(payload, "port", DEFAULT_SSH_PORT)
    api_port = _int_field(payload, "api_port", DEFAULT_API_PORT)

    repo_url = _str_field(payload, "repo_url", DEFAULT_REPO_URL) or DEFAULT_REPO_URL
    if repo_url.startswith("git@"):
        if any(ch.isspace() for ch in repo_url) or len(repo_url) > 500:
            raise DeployError("DEPLOY_VALIDATION_ERROR", "repo_url is not valid")
    else:
        repo_url = _validate_http_url(repo_url, "repo_url")
        if not repo_url:
            raise DeployError("DEPLOY_VALIDATION_ERROR", "repo_url is required")

    branch = _str_field(payload, "branch", DEFAULT_BRANCH) or DEFAULT_BRANCH
    if (
        len(branch) > 200
        or ".." in branch
        or branch.startswith("-")
        or not _BRANCH_RE.fullmatch(branch)
    ):
        raise DeployError("DEPLOY_VALIDATION_ERROR", "branch is not valid")

    pypi_index = _str_field(payload, "pypi_index", DEFAULT_PYPI_INDEX)
    pypi_index = _validate_http_url(pypi_index, "pypi_index")

    private_key = payload.get("private_key")
    if private_key is not None:
        if not isinstance(private_key, str):
            raise DeployError(
                "DEPLOY_VALIDATION_ERROR", "private_key must be a string"
            )
        private_key = private_key.strip() + "\n" if private_key.strip() else ""
        if private_key and "PRIVATE KEY" not in private_key[:200]:
            raise DeployError(
                "DEPLOY_VALIDATION_ERROR",
                "private_key does not look like an SSH private key",
            )
        if len(private_key.encode("utf-8", "replace")) > MAX_PRIVATE_KEY_BYTES:
            raise DeployError("DEPLOY_VALIDATION_ERROR", "private_key is too large")

    key_path = _str_field(payload, "key_path")
    if key_path:
        expanded = Path(key_path).expanduser()
        if not expanded.is_file():
            raise DeployError(
                "DEPLOY_VALIDATION_ERROR", f"key file not found: {expanded}"
            )
        key_path = str(expanded)

    return {
        "host": host,
        "user": user,
        "port": port,
        "api_port": api_port,
        "repo_url": repo_url,
        "branch": branch,
        "pypi_index": pypi_index,
        "private_key": private_key or "",
        "key_path": key_path,
    }


# ------------------------------------------------------------------- ssh bits


def _find_ssh() -> str:
    candidates = [shutil.which("ssh")]
    if os.name == "nt":
        candidates += [
            r"C:\Windows\System32\OpenSSH\ssh.exe",
            r"C:\Program Files\Git\usr\bin\ssh.exe",
        ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise DeployError(
        "SSH_NOT_FOUND",
        "no ssh client found on this machine "
        "(Windows: enable the OpenSSH Client optional feature)",
    )


def _restrict_windows_key_acl(path: str) -> None:
    """Windows OpenSSH rejects keys readable by other accounts."""
    if os.name != "nt":
        return
    user = os.environ.get("USERNAME") or ""
    if not user:
        return
    try:
        subprocess.run(
            ["icacls", path, "/inheritance:r", "/grant:r", f"{user}:R"],
            capture_output=True,
            timeout=15,
            **hidden_window_kwargs(),
        )
    except Exception:  # noqa: BLE001 - 尽力而为；ssh 会给出明确报错
        pass


def _materialize_private_key(private_key: str) -> str:
    fd, path = tempfile.mkstemp(prefix="keeper-cloud-key-", suffix=".pem")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(private_key)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        _restrict_windows_key_acl(path)
        return path
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise


def build_ssh_command(params: Mapping[str, Any], key_file: str) -> list[str]:
    command = [
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-p",
        str(params["port"]),
    ]
    if key_file:
        command += ["-i", key_file, "-o", "IdentitiesOnly=yes"]
    command += [f"{params['user']}@{params['host']}", "bash", "-s"]
    return [_find_ssh(), *command]


def _execute_ssh(
    command: list[str],
    script: str,
    on_line: Callable[[str], None],
) -> int:
    """把脚本通过 stdin 交给远端 ``bash -s``，逐行回调输出，返回退出码。"""

    # 用二进制管道写入，避免 Windows 文本模式把换行改成 CRLF
    # （远端 bash 会把 ``pipefail\r`` 当成非法选项）。
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **hidden_window_kwargs(),
    )
    try:
        assert process.stdin is not None
        process.stdin.write(script.encode("utf-8"))
        process.stdin.close()
        assert process.stdout is not None
        for raw_line in iter(process.stdout.readline, b""):
            on_line(raw_line.decode("utf-8", "replace").rstrip("\r\n"))
        return process.wait()
    except Exception:
        if process.poll() is None:
            kill_process_tree(process.pid)
        raise


def build_remote_script(
    *,
    repo_url: str,
    branch: str,
    pypi_index: str,
    api_port: int,
    target_dir: str = DEFAULT_TARGET_DIR,
) -> str:
    """在服务器上执行的部署脚本；Token 只通过末尾标记回传，不写入日志。"""

    q = shlex.quote
    return f"""set -eo pipefail
REPO={q(repo_url)}
BRANCH={q(branch)}
MIRROR={q(pypi_index)}
API_PORT={q(str(api_port))}
TARGET={q(target_dir)}

log() {{ printf '[deploy] %s\\n' "$*"; }}

if sudo -n true >/dev/null 2>&1; then SUDO_OK=1; else SUDO_OK=0; fi

if ! command -v git >/dev/null 2>&1; then
  if [ "$SUDO_OK" != 1 ]; then log "git is missing and passwordless sudo is unavailable"; exit 11; fi
  log "installing git..."
  sudo -n apt-get update -y >/dev/null
  sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y git curl ca-certificates >/dev/null
fi

NEED_DOCKER_SUDO=0
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  NEED_DOCKER_SUDO=0
elif command -v docker >/dev/null 2>&1 && [ "$SUDO_OK" = 1 ] && sudo -n docker info >/dev/null 2>&1; then
  NEED_DOCKER_SUDO=1
else
  if [ "$SUDO_OK" != 1 ]; then log "Docker is not usable and passwordless sudo is unavailable"; exit 12; fi
  log "installing Docker..."
  if ! command -v curl >/dev/null 2>&1; then
    sudo -n apt-get update -y >/dev/null
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y curl ca-certificates >/dev/null
  fi
  curl -fsSL https://get.docker.com | sudo -n sh
  sudo -n systemctl enable --now docker >/dev/null 2>&1 || true
  NEED_DOCKER_SUDO=1
fi
dk() {{ if [ "$NEED_DOCKER_SUDO" = 1 ]; then sudo -n docker "$@"; else docker "$@"; fi; }}
if ! dk compose version >/dev/null 2>&1; then log "docker compose plugin is missing"; exit 13; fi

if [ "$SUDO_OK" = 1 ]; then
  sudo -n mkdir -p "$TARGET"
  sudo -n chown "$(id -u):$(id -g)" "$TARGET" 2>/dev/null || true
fi
mkdir -p "$TARGET" || {{ log "cannot create $TARGET"; exit 14; }}

TMP="$(mktemp -d)"
cleanup() {{ rm -rf "$TMP"; }}
trap cleanup EXIT
log "fetching code ($BRANCH)..."
CLONED=0
for ATTEMPT in 1 2 3; do
  rm -rf "$TMP/src"
  if git clone --depth 1 --branch "$BRANCH" "$REPO" "$TMP/src" >/dev/null; then CLONED=1; break; fi
  log "git clone attempt $ATTEMPT failed; retrying in 3s..."
  sleep 3
done
if [ "$CLONED" != 1 ]; then log "git clone failed after 3 attempts; check repo URL, branch and network"; exit 15; fi
rm -rf "$TMP/src/.git"
cp -a "$TMP/src/." "$TARGET/"
log "code updated in $TARGET"

ENV_FILE="$TARGET/deploy/cloud/.env"
TOKEN=""
if [ -f "$ENV_FILE" ]; then
  TOKEN="$(grep -E '^KEEPER_CLOUD_TOKEN=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
fi
gen_hex() {{
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex "$1"; else head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \\n'; fi
}}
if [ ! -f "$ENV_FILE" ]; then
  [ -n "$TOKEN" ] || TOKEN="$(gen_hex 32)"
  cat > "$ENV_FILE" <<EOF
KEEPER_CLOUD_TOKEN=$TOKEN
KEEPER_CLOUD_DB_PASSWORD=$(gen_hex 16)
KEEPER_CLOUD_RABBITMQ_PASSWORD=$(gen_hex 16)
KEEPER_CLOUD_WORKSPACE_DIR=/srv/keeper-cloud/workspaces
KEEPER_CLOUD_API_PORT=$API_PORT
EOF
  chmod 600 "$ENV_FILE"
  log "generated deploy/cloud/.env (token and service passwords)"
fi
if [ -z "$TOKEN" ]; then log "existing .env has no KEEPER_CLOUD_TOKEN"; exit 16; fi
EFFECTIVE_PORT="$(grep -E '^KEEPER_CLOUD_API_PORT=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
[ -n "$EFFECTIVE_PORT" ] || EFFECTIVE_PORT="$API_PORT"
WORKSPACE_DIR="$(grep -E '^KEEPER_CLOUD_WORKSPACE_DIR=' "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
[ -n "$WORKSPACE_DIR" ] || WORKSPACE_DIR="/srv/keeper-cloud/workspaces"
if [ "$SUDO_OK" = 1 ]; then sudo -n mkdir -p "$WORKSPACE_DIR"; fi

cd "$TARGET/deploy/cloud"
log "building cloud images (first build can take several minutes)..."
if [ -n "$MIRROR" ]; then
  dk compose build --build-arg PIP_INDEX_URL="$MIRROR" || {{ log "image build failed"; exit 17; }}
else
  dk compose build || {{ log "image build failed"; exit 17; }}
fi
log "starting cloud services..."
dk compose up -d || {{ log "docker compose up failed"; exit 18; }}
log "cloud services started"
printf '__KEEPER_DEPLOY_PORT__=%s\\n' "$EFFECTIVE_PORT"
printf '__KEEPER_DEPLOY_TOKEN__=%s\\n' "$TOKEN"
"""


def _base_url(host: str, port: int) -> str:
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port == 80:
        return f"http://{host}"
    return f"http://{host}:{port}"


def _probe_health(base_url: str, token: str, *, attempts: int = 10) -> tuple[bool, str]:
    client = CloudClient(base_url, token, timeout=8.0)
    last_message = ""
    for index in range(max(1, attempts)):
        result = client.check()
        if result.get("ok"):
            return True, ""
        last_message = str(result.get("message") or result.get("code") or "unknown")
        if index + 1 < attempts:
            time.sleep(3.0)
    return False, last_message


# ----------------------------------------------------------------- job runner


def _log_line(job: DeployJob, text: str) -> None:
    line = text.rstrip("\r\n")
    with _LOCK:
        job.logs.append(line)
        if len(job.logs) > MAX_LOGS:
            del job.logs[: len(job.logs) - MAX_LOGS]


def public_job(job: DeployJob) -> dict[str, Any]:
    with _LOCK:
        logs = list(job.logs)
        return {
            "id": job.id,
            "state": job.state,
            "logs": logs,
            "error": job.error,
            "error_code": job.error_code,
            "base_url": job.base_url,
        }


def _finish_job(job: DeployJob, state: str, **extra: Any) -> None:
    with _LOCK:
        job.state = state
        job.finished_at = time.time()
        for key, value in extra.items():
            setattr(job, key, value)


def _run_job(
    job: DeployJob,
    params: dict[str, Any],
    on_success: Callable[[str, str], None] | None,
) -> None:
    global _ACTIVE_ID
    key_file = ""
    temporary_key = ""
    try:
        if params["private_key"]:
            temporary_key = _materialize_private_key(params["private_key"])
            key_file = temporary_key
        elif params["key_path"]:
            key_file = params["key_path"]

        log = lambda text: _log_line(job, text)
        log(f"connecting to {params['user']}@{params['host']}:{params['port']} ...")
        try:
            command = build_ssh_command(params, key_file)
        except DeployError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DeployError("SSH_NOT_FOUND", f"cannot build ssh command: {exc}") from exc

        script = build_remote_script(
            repo_url=params["repo_url"],
            branch=params["branch"],
            pypi_index=params["pypi_index"],
            api_port=params["api_port"],
        )
        token = ""
        effective_port = params["api_port"]

        def handle_line(line: str) -> None:
            nonlocal token, effective_port
            if line.startswith("__KEEPER_DEPLOY_TOKEN__="):
                token = line.split("=", 1)[1].strip()
                return
            if line.startswith("__KEEPER_DEPLOY_PORT__="):
                raw = line.split("=", 1)[1].strip()
                try:
                    effective_port = int(raw)
                except ValueError:
                    pass
                return
            log(line)

        try:
            returncode = _execute_ssh(command, script, handle_line)
        except OSError as exc:
            raise DeployError(
                "SSH_NOT_FOUND",
                f"cannot start ssh: {exc}",
                status_code=400,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise DeployError(
                "DEPLOY_FAILED", "ssh connection timed out", status_code=502
            ) from exc
        if returncode != 0:
            raise DeployError(
                "DEPLOY_FAILED",
                f"remote deployment failed (ssh exit {returncode})",
                status_code=502,
            )
        if not token:
            raise DeployError(
                "DEPLOY_FAILED",
                "remote script did not return a cloud token",
                status_code=502,
            )

        base_url = _base_url(params["host"], effective_port)
        log(f"checking cloud health at {base_url}/healthz ...")
        ok, detail = _probe_health(base_url, token)
        if not ok:
            raise DeployError(
                "HEALTH_CHECK_FAILED",
                f"cloud started but health check failed: {detail}. "
                f"Make sure port {effective_port} is open in the cloud firewall/security group.",
                status_code=502,
            )
        if on_success is not None:
            on_success(base_url, token)
        log(f"cloud is ready at {base_url}")
        log("cloud URL and token saved to keeper settings")
        _finish_job(job, "succeeded", base_url=base_url)
    except DeployError as exc:
        _log_line(job, f"error: {exc.message}")
        _finish_job(
            job,
            "failed",
            error=exc.message,
            error_code=exc.code,
        )
    except Exception as exc:  # noqa: BLE001 - 部署线程不能把异常抛丢
        message = f"unexpected deployment error: {exc}"
        _log_line(job, message)
        _finish_job(job, "failed", error=message, error_code="DEPLOY_FAILED")
    finally:
        if temporary_key:
            try:
                os.unlink(temporary_key)
            except OSError:
                pass
        with _LOCK:
            if _ACTIVE_ID == job.id:
                _ACTIVE_ID = None


def start_deploy(
    payload: Any,
    *,
    on_success: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """校验参数并启动后台部署线程；同一时间只允许一个部署任务。"""

    global _ACTIVE_ID
    params = validate_deploy_payload(payload)
    with _LOCK:
        if _ACTIVE_ID is not None:
            active = _JOBS.get(_ACTIVE_ID)
            if active is not None and active.state == "running":
                raise DeployError(
                    "DEPLOY_IN_PROGRESS",
                    "another cloud deployment is already running",
                    status_code=409,
                )
        job = DeployJob(id=uuid.uuid4().hex[:12])
        _JOBS[job.id] = job
        _ACTIVE_ID = job.id
        # 只保留最近 20 条历史任务。
        if len(_JOBS) > 20:
            for old_id in sorted(_JOBS, key=lambda i: _JOBS[i].started_at):
                if old_id != job.id and _JOBS[old_id].state != "running":
                    _JOBS.pop(old_id, None)
                    if len(_JOBS) <= 20:
                        break
    thread = threading.Thread(
        target=_run_job,
        args=(job, params, on_success),
        name=f"keeper-cloud-deploy-{job.id}",
        daemon=True,
    )
    thread.start()
    return public_job(job)


def get_deploy_job(job_id: str) -> dict[str, Any] | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id or ""):
        return None
    with _LOCK:
        job = _JOBS.get(job_id)
    if job is None:
        return None
    return public_job(job)


__all__ = [
    "DEFAULT_BRANCH",
    "DEFAULT_PYPI_INDEX",
    "DEFAULT_REPO_URL",
    "DeployError",
    "build_remote_script",
    "build_ssh_command",
    "get_deploy_job",
    "public_job",
    "start_deploy",
    "validate_deploy_payload",
]
