"""A local IPC bridge to the existing SmartAPI connector, without retaining login inputs."""
from collections import deque
import json
from ipaddress import ip_address
import os
from pathlib import Path
import re
import selectors
import subprocess
import threading
import time

from dotenv import dotenv_values

ROOT = Path.home() / "krishna-jarvis-sandbox"
BASE = Path(__file__).resolve().parent
CONFIG = (
    "ANGEL_ONE_API_KEY", "ANGEL_ONE_CLIENT_CODE", "ANGEL_ONE_PUBLIC_IP",
    "ANGEL_ONE_LOCAL_IP", "ANGEL_ONE_MAC_ADDRESS",
)


def broker_configuration_valid(environment=None, path=None):
    env = os.environ if environment is None else environment
    try:
        config = dotenv_values(ROOT / ".env" if path is None else path, interpolate=False)
        values = [(env.get(key) or config.get(key) or "").strip() for key in CONFIG[:3]]
        if not all(values):
            return False
        ip_address(values[2])
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        return False


class LocalAngelError(RuntimeError):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


class LocalAngel:
    def __init__(self):
        self.process = None
        self.lock = threading.Lock()
        self.attempt_lock = threading.Lock()
        self.attempts = deque()
        self.started_ms = 0
        self.connected = False

    def start(self):
        config = dotenv_values(ROOT / ".env", interpolate=False)
        env = {"PATH": os.getenv("PATH", "/opt/homebrew/bin:/usr/bin:/bin")}
        env.update({key: value for key in CONFIG if (value := os.getenv(key) or config.get(key))})
        if not all(key in env for key in CONFIG[:3]):
            raise LocalAngelError("Existing SmartAPI configuration is incomplete.")
        try:
            return subprocess.Popen(
                [str(ROOT / "node_modules/.bin/tsx"), str(BASE / "angel_one_bridge.mts"),
                 str(ROOT / "server/angelOne.service.ts"), str(BASE / ".jarvis/angel_one_instruments.json"),
                 str(BASE / ".jarvis/angel_live_options.json")],
                cwd=BASE, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True,
            )
        except OSError as error:
            raise LocalAngelError("The existing SmartAPI connector could not start.") from error

    def call(self, action, **arguments):
        with self.lock:
            if not self.process or self.process.poll() is not None:
                self.connected = False
                self.started_ms = int(time.time() * 1000)
                self.process = self.start()
            try:
                self.process.stdin.write(json.dumps({"action": action, **arguments}) + "\n")
                self.process.stdin.flush()
                with selectors.DefaultSelector() as selector:
                    selector.register(self.process.stdout, selectors.EVENT_READ)
                    if not selector.select(240 if action in {"nifty", "sensex"} else 25):
                        raise TimeoutError()
                reply = json.loads(self.process.stdout.readline())
            except (OSError, ValueError) as error:
                self.process.kill()
                self.process.wait(timeout=5)
                self.process = None
                self.connected = False
                raise LocalAngelError("The local SmartAPI connector stopped or timed out.") from error
            if not reply.get("ok"):
                if reply.get("status") == 401:
                    self.connected = False
                raise LocalAngelError(reply.get("error", "Broker request failed."), reply.get("status", 502))
            result = reply["data"]
            if action in {"connect", "disconnect", "status"}:
                self.connected = result.get("connected") is True
            return result

    def connect(self, pin, totp):
        if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{4,6}", pin) or not isinstance(totp, str) or not re.fullmatch(r"[0-9]{6}", totp):
            raise LocalAngelError("Enter the broker PIN and current six-digit TOTP.", 400)
        with self.attempt_lock:
            at = time.monotonic()
            while self.attempts and at - self.attempts[0] > 60:
                self.attempts.popleft()
            if len(self.attempts) >= 5:
                raise LocalAngelError("Wait one minute before trying again.", 429)
            self.attempts.append(at)
        self.call("connect", pin=pin, totp=totp)
        return self.call("status")


LOCAL_ANGEL = LocalAngel()
