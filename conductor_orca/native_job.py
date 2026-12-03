"""Coordinator-owned native app-server transport. The receipt is always redacted."""
import argparse
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time

from .alias import ConfigError, check_job
from .common import load_json, load_policy
from .jobs import (AUTHENTICATED_REQUEST_UNAVAILABLE, JobError, add_arguments, canonical,
                   verify_orca_worktree)

PERMISSIONS = "conductor_job"
PROVIDER = "openai"
LOGIN = "chatgpt"
FEATURES_OFF = ("apps", "plugins", "remote_plugin", "hooks", "computer_use", "in_app_browser",
                "image_generation", "multi_agent_v2", "shell_snapshot", "skill_search",
                "skill_mcp_dependency_install", "tool_suggest", "system_proxy_fallback")


class LaunchError(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise LaunchError(reason)


class AppServer:
    def __init__(self, process, seconds):
        self.process = process
        self.deadline = time.monotonic() + seconds
        self.sequence = 0
        self.buffer = b""
        self.early_completion = None

    def send(self, method, params, request_id=None):
        message = {"method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        try:
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            self.process.stdin.flush()
        except OSError:
            raise LaunchError("native app-server unavailable") from None

    def receive(self):
        require(time.monotonic() < self.deadline, "native app-server timed out")
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b"\n" not in self.buffer:
                if not selector.select(max(0, self.deadline - time.monotonic())):
                    raise LaunchError("native app-server timed out")
                chunk = os.read(self.process.stdout.fileno(), 65536)
                require(chunk, "native app-server unavailable")
                self.buffer += chunk
                require(len(self.buffer) <= 8 * 1024 * 1024, "native app-server response too large")
        line, self.buffer = self.buffer.split(b"\n", 1)
        try:
            message = json.loads(line)
        except ValueError:
            raise LaunchError("invalid native app-server response") from None
        require(isinstance(message, dict), "invalid native app-server response")
        return message

    def call(self, method, params):
        self.sequence += 1
        self.send(method, params, self.sequence)
        while True:
            message = self.receive()
            if "id" not in message:
                if method == "turn/start" and message.get("method") == "turn/completed":
                    self.early_completion = message
                continue
            require(message.get("id") == self.sequence and "method" not in message,
                    "unexpected native app-server request or reply")
            require("error" not in message and isinstance(message.get("result"), dict),
                    "native app-server refused " + method)
            return message["result"]

    def wait_for_turn(self, thread_id, turn_id):
        while True:
            message, self.early_completion = self.early_completion or self.receive(), None
            require("id" not in message, "unexpected native app-server request")
            params = message.get("params") or {}
            if (message.get("method") == "turn/completed" and params.get("threadId") == thread_id
                    and (params.get("turn") or {}).get("id") == turn_id):
                require(params["turn"].get("status") == "completed", "native turn failed")
                return


def private_regular(path):
    if not canonical(path):
        return False
    info = os.stat(path)
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def executable(path):
    return canonical(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def settings_from(path):
    require(private_regular(path), "coordinator settings must be a private canonical file")
    settings = load_json(path)
    keys = {"schema_version", "codex_binary", "orca_binary", "auth_file",
            "account_email_sha256", "workspace_sha256", "plan"}
    require(isinstance(settings, dict) and set(settings) == keys and type(settings["schema_version"]) is int
            and settings["schema_version"] == 1, "invalid coordinator settings")
    require(all(isinstance(settings[key], str) and re.fullmatch(r"[0-9a-f]{64}", settings[key])
                for key in ("account_email_sha256", "workspace_sha256"))
            and settings["plan"] == "pro", "invalid approved subscription binding")
    return settings


def verify_orca(orca, grant):
    require(executable(orca), "pinned Orca executable unavailable")
    verify_orca_worktree(grant, orca)


def session_config(worktree, state, auth_file):
    features = "\n".join(f"{name} = false" for name in FEATURES_OFF)
    return (
        'cli_auth_credentials_store = "file"\n'
        'chatgpt_base_url = "https://chatgpt.com/backend-api/"\n'
        'approval_policy = "never"\n'
        'web_search = "disabled"\n'
        'allow_login_shell = false\n'
        f'default_permissions = "{PERMISSIONS}"\n'
        '[analytics]\nenabled = false\n'
        '[shell_environment_policy]\ninherit = "none"\n'
        '[shell_environment_policy.set]\nPATH = "/usr/bin:/bin"\n'
        '[features]\n' + features + '\nskip_host_skill_discovery = true\n'
        f'[permissions.{PERMISSIONS}.filesystem]\n'
        '":minimal" = "read"\n'
        f'{json.dumps(worktree, ensure_ascii=False)} = "write"\n'
        f'{json.dumps(str(state), ensure_ascii=False)} = "none"\n'
        f'{json.dumps(auth_file, ensure_ascii=False)} = "none"\n'
        f'[permissions.{PERMISSIONS}.network]\nenabled = false\n'
        f'[projects.{json.dumps(worktree, ensure_ascii=False)}]\ntrust_level = "untrusted"\n'
    )


@contextmanager
def start_server(settings, worktree, seconds):
    require(sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK),
            "tested native sandbox unavailable")
    require(executable(settings["codex_binary"]), "pinned native Codex executable unavailable")
    require(private_regular(settings["auth_file"]), "approved native ChatGPT login store unavailable")
    with tempfile.TemporaryDirectory(prefix="conductor-native-") as temp:
        state = Path(temp).resolve()
        isolated_home = state / "home"
        codex_home = state / "codex"
        isolated_home.mkdir(mode=0o700)
        codex_home.mkdir(mode=0o700)
        (codex_home / "config.toml").write_text(session_config(worktree, state, settings["auth_file"]))
        # The native credential reader follows this link. The launcher never handles credential contents.
        (codex_home / "auth.json").symlink_to(settings["auth_file"])
        environment = {"HOME": str(isolated_home), "CODEX_HOME": str(codex_home),
                       "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "TMPDIR": str(state)}
        command = [settings["codex_binary"], "app-server", "--listen", "stdio://", "--strict-config",
                   "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"']
        with subprocess.Popen(command, cwd=worktree, env=environment, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True) as process:
            try:
                yield AppServer(process, seconds)
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()


def preflight(server, settings, worktree, receipt):
    server.call("initialize", {"clientInfo": {"name": "conductor-native-job", "version": "1"},
                               "capabilities": {"experimentalApi": True}})
    server.send("initialized", {})
    result = server.call("account/read", {"refreshToken": False})
    account = result.get("account") or {}
    email = account.get("email")
    receipt["account_match"] = bool(isinstance(email, str) and hmac.compare_digest(
        hashlib.sha256(email.strip().casefold().encode()).hexdigest(), settings["account_email_sha256"]))
    require(receipt["account_match"] and account.get("type") == LOGIN and account.get("planType") == settings["plan"],
            "approved ChatGPT subscription did not match")
    routing = result.get("workspaceRouting") or {}
    workspace = routing.get("chatgptAccountId")
    receipt["workspace_match"] = bool(isinstance(workspace, str) and hmac.compare_digest(
        hashlib.sha256(workspace.encode()).hexdigest(), settings["workspace_sha256"]))
    require(receipt["workspace_match"] and
            routing.get("backendOrigin") in ("https://chatgpt.com", "https://chatgpt.com/"),
            "approved native ChatGPT workspace did not match")
    response = server.call("config/read", {"includeLayers": False, "cwd": worktree})
    config = response["config"]
    require(config.get("model_provider") == PROVIDER and config.get("forced_login_method") == LOGIN
            and config.get("approval_policy") == "never" and config.get("web_search") == "disabled",
            "effective native provider, login or execution config did not match")
    receipt.update(provider=PROVIDER, login=LOGIN)


def verify_included_usage(server, settings):
    limits = server.call("account/rateLimits/read", {})
    workspace = limits.get("accountId")
    require(isinstance(workspace, str) and
            hmac.compare_digest(hashlib.sha256(workspace.encode()).hexdigest(), settings["workspace_sha256"])
            and limits.get("ordinaryUsageAllowed") is True,
            "included native Codex usage unavailable")


def start_thread(server, worktree, model):
    thread = server.call("thread/start", {
        "cwd": worktree, "model": model, "modelProvider": PROVIDER, "approvalPolicy": "never",
        "permissions": PERMISSIONS, "runtimeWorkspaceRoots": [worktree], "selectedCapabilityRoots": [],
        "dynamicTools": [], "ephemeral": True, "allowProviderModelFallback": False,
    })
    profile = thread.get("activePermissionProfile") or {}
    sandbox = thread.get("sandbox") or {}
    require(thread.get("cwd") == worktree and thread.get("model") == model
            and thread.get("modelProvider") == PROVIDER and thread.get("approvalPolicy") == "never"
            and thread.get("runtimeWorkspaceRoots") == [worktree]
            and profile.get("id") == PERMISSIONS and not profile.get("extends")
            and sandbox.get("type") in ("readOnly", "workspaceWrite") and sandbox.get("networkAccess") is False,
            "effective native thread or sandbox did not match")
    require(all(path == worktree for path in sandbox.get("writableRoots") or []),
            "native thread advertised an extra writable root")
    require(all(canonical(path) and os.path.commonpath([worktree, path]) == worktree
                for path in thread.get("instructionSources") or []),
            "native thread found instructions outside the job worktree")
    return thread["thread"]["id"]


def require_authenticated_request(receipt):
    # Item ownership, host sign-in, and worktree metadata do not prove which live request invoked this process.
    # Keep this boundary closed until Orca can supply a runtime-verified request bound to the process and target.
    receipt["launch_gate"] = AUTHENTICATED_REQUEST_UNAVAILABLE
    raise LaunchError("Orca does not supply a verified current request binding for this launch")


def run(args, prompt, receipt):
    if args.dry_run:
        job, grant, checked = check_job(load_policy(args.policy), args.profile, args.job, args.bot,
                                        args.sender, args.worktree)
        require(checked["verdict"] == "pass", "job Git identity was refused")
        if "item_ref" not in job:
            verify_orca_worktree(grant)
        receipt["target_verified"] = True
    request = require_authenticated_request(receipt)
    if args.dry_run:
        return "preflight_pass"

    settings = settings_from(args.settings)
    policy = load_policy(args.policy)
    job, grant, checked = check_job(policy, request.profile, request.item, request.bot, request.sender,
                                    request.worktree)
    require(checked["verdict"] == "pass", "job Git identity was refused")
    require("item_ref" in job, "native launch requires a pinned Orca item")
    worktree = grant["worktree"]
    for protected in (args.settings, args.policy, settings["auth_file"], settings["codex_binary"],
                      settings["orca_binary"]):
        require(canonical(protected) and os.path.commonpath([worktree, protected]) != worktree,
                "coordinator inputs overlap the job worktree")
    verify_orca(settings["orca_binary"], grant)
    receipt["target_verified"] = True
    model = job["selector"].split("/", 1)[1]
    with start_server(settings, worktree, args.timeout) as server:
        preflight(server, settings, worktree, receipt)
        verify_included_usage(server, settings)
        receipt["included_usage"] = True
        thread_id = start_thread(server, worktree, model)
        receipt["thread_verified"] = True
        # Recheck target binding before consuming the coordinator's prompt.
        _, _, checked = check_job(policy, request.profile, request.item, request.bot, request.sender, worktree)
        require(checked["verdict"] == "pass", "job Git identity changed during preflight")
        verify_orca(settings["orca_binary"], grant)
        message = prompt.read(1024 * 1024 + 1)
        require(message.strip() and len(message) <= 1024 * 1024, "missing or oversized coordinator prompt")
        receipt["turn_requested"] = True
        turn = server.call("turn/start", {"threadId": thread_id, "input": [{"type": "text", "text": message}]})
        receipt["turn_started"] = True
        server.wait_for_turn(thread_id, turn["turn"]["id"])
        return "completed"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a native Codex job and require an authenticated Orca launch.")
    parser.add_argument("profile")
    parser.add_argument("--policy", required=True, help="coordinator-owned canonical policy directory")
    parser.add_argument("--settings", help="coordinator-owned private settings JSON for an authenticated launch")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--dry-run", "--preflight-only", action="store_true",
                        help="verify policy and target metadata only, without starting Codex or reading stdin")
    add_arguments(parser, worktree=True)
    args = parser.parse_args(argv)
    receipt = {"schema_version": 1, "verdict": "refused", "account_match": False, "workspace_match": False,
               "target_verified": False,
               "thread_verified": False, "turn_requested": False, "turn_started": False}
    try:
        require(0 < args.timeout <= 3600, "invalid native job timeout")
        receipt["verdict"] = run(args, sys.stdin, receipt)
    except LaunchError as exc:
        receipt["reason"] = str(exc)
    except (JobError, ConfigError):
        receipt["reason"] = "job grant or Git binding was refused"
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        receipt["reason"] = "coordinator input or native transport unavailable"
    print(json.dumps(receipt, sort_keys=True))
    return 2 if receipt["verdict"] == "refused" else 0
