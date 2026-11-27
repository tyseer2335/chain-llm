"""SSH to the devices: run a command, copy a file. Uses your SSH keys (ssh-agent, or the
keys in ~/.ssh); the app never asks for or stores passwords.

A host's key is remembered the first time the app connects (in the app's own
known_hosts file) and checked every time after, so a different machine answering on the
same address is refused.
"""

import os
import socket
import sys
import threading
from pathlib import Path

import paramiko


class SSHError(Exception):
    pass


def app_dir():
    """Where the app keeps its settings: %APPDATA% on Windows, ~/Library/Application Support
    on macOS, $XDG_CONFIG_HOME (or ~/.config) elsewhere."""
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"])
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = base / "prima-control"
    path.mkdir(parents=True, exist_ok=True)
    return path


class Connection:
    """One SSH connection to one device, reopened when it drops. Thread-safe."""

    def __init__(self, host, user, port=22, timeout=10):
        self.host, self.user, self.port, self.timeout = host, user, int(port), timeout
        self._client = None
        self._lock = threading.Lock()

    def _connect(self):
        client = paramiko.SSHClient()
        known = app_dir() / "known_hosts"
        known.touch(exist_ok=True)
        client.load_host_keys(str(known))
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())  # first contact only; then checked
        try:
            client.connect(self.host, port=self.port, username=self.user, timeout=self.timeout,
                           banner_timeout=self.timeout, auth_timeout=self.timeout,
                           allow_agent=True, look_for_keys=True)
        except paramiko.BadHostKeyException as e:
            raise SSHError(f"{self.host}'s host key changed. If the device was reinstalled, remove its line "
                           f"from {known}.") from e
        except paramiko.AuthenticationException as e:
            raise SSHError(f"SSH key not accepted by {self.user}@{self.host}. Add your public key to "
                           f"~/.ssh/authorized_keys on the device.") from e
        except (socket.timeout, TimeoutError) as e:
            raise SSHError(f"No answer from {self.host}:{self.port} (timed out).") from e
        except (OSError, paramiko.SSHException) as e:
            raise SSHError(f"Can't connect to {self.host}:{self.port}: {e}") from e
        client.save_host_keys(str(known))
        return client

    def _get(self):
        if self._client is None or not self._client.get_transport() or not self._client.get_transport().is_active():
            self._client = self._connect()
        return self._client

    def run(self, command, timeout=60):
        """Run a command; return (exit code, stdout, stderr)."""
        with self._lock:
            client = self._get()
            try:
                _, out, err = client.exec_command(command, timeout=timeout)
                stdout = out.read().decode("utf-8", "replace")
                stderr = err.read().decode("utf-8", "replace")
                return out.channel.recv_exit_status(), stdout, stderr
            except (socket.timeout, TimeoutError) as e:
                raise SSHError(f"{self.host}: command timed out") from e
            except (OSError, paramiko.SSHException) as e:
                self._client = None
                raise SSHError(f"{self.host}: {e}") from e

    def put(self, local, remote, progress=None):
        with self._lock:
            sftp = self._get().open_sftp()
            try:
                sftp.put(str(local), remote, callback=progress)
            finally:
                sftp.close()

    def get(self, remote, local, progress=None):
        with self._lock:
            sftp = self._get().open_sftp()
            try:
                sftp.get(remote, str(local), callback=progress)
            finally:
                sftp.close()

    def close(self):
        with self._lock:
            if self._client:
                self._client.close()
                self._client = None
