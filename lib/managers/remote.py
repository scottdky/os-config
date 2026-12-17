"""Remote SSH manager implementation."""

import os
import shlex
import shutil
import socket
from uuid import uuid4

import paramiko

from .base import BaseManager, CommandResult


class SSHManager(BaseManager):
    """Execute operations on remote host via SSH"""

    def __init__(self, hostName: str, userName: str | None = None,
                 keyFilename: str | None = None, password: str | None = None,
                 allowInteractiveSudo: bool = True) -> None:
        super().__init__(allowInteractiveSudo=allowInteractiveSudo)
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        self.connect_kwargs = {'hostname': hostName}
        if userName:
            self.connect_kwargs['username'] = userName
        if keyFilename:
            self.connect_kwargs['key_filename'] = keyFilename
        if password:
            self.connect_kwargs['password'] = password

        self.sftp = None

    def __enter__(self) -> "SSHManager":
        try:
            self.client.connect(**self.connect_kwargs)
        except socket.gaierror as exc:
            self.client.close()
            hostName = self.connect_kwargs['hostname']
            raise ConnectionError(
                f"Cannot resolve SSH hostname '{hostName}': {exc.strerror}. "
                "Try the Pi's .local hostname or its IP address."
            ) from exc
        self.sftp = self.client.open_sftp()
        return self

    def run(self, command: str, sudo: bool = False) -> CommandResult:
        """Execute a command on remote host"""
        password = self.connect_kwargs.get('password') if sudo else None
        if sudo:
            sudoOptions = "-S -p ''" if password is not None else '-n'
            # Passwordless sudo may leave the supplied password unread. Keep it
            # out of the command's stdin, and run the whole command as root.
            script = 'exec </dev/null\n' + command
            command = f'sudo {sudoOptions} -- /bin/bash -c {shlex.quote(script)}'

        stdin, stdout, stderr = self.client.exec_command(command)
        if password is not None:
            stdin.write(password + '\n')
        # Paramiko flushes pending input and sends EOF on close. A rejected
        # password must fail instead of waiting for another password forever.
        stdin.close()
        exit_status = stdout.channel.recv_exit_status()

        output = stdout.read().decode()
        error = stderr.read().decode()

        # The caller decides whether a nonzero status is an expected probe result
        # or a failure. run_or_raise and operation reports surface real failures.
        return CommandResult(output, error, exit_status)

    def exists(self, remotePath: str) -> bool:
        """Check if remote file/directory exists"""
        try:
            self.sftp.stat(remotePath)
            return True
        except FileNotFoundError:
            return False

    def put(self, localPath: str, remotePath: str, sudo: bool = False) -> None:
        """Upload file to remote host"""
        if sudo:
            tempPath = f'/tmp/os-config-{uuid4().hex}'
            try:
                # Restrict the empty temporary file before uploading sensitive contents.
                with self.sftp.open(tempPath, 'wx') as destination:
                    destination.chmod(0o600)
                    with open(localPath, 'rb') as source:
                        shutil.copyfileobj(source, destination)
                self.run_or_raise(f'mv -- {shlex.quote(tempPath)} {shlex.quote(remotePath)}', sudo=True)
            finally:
                self.run(f'rm -f -- {shlex.quote(tempPath)}')
        else:
            self.sftp.put(localPath, remotePath)
        print(f"Uploaded {localPath} -> {remotePath}")

    def get(self, remotePath: str, localPath: str, sudo: bool = False) -> None:
        """Download file from remote host"""
        if sudo:
            tempPath = f'/tmp/{os.path.basename(remotePath)}'
            self.run(f'cp {remotePath} {tempPath}', sudo=True)
            self.run(f'chmod 644 {tempPath}', sudo=True)
            self.sftp.get(tempPath, localPath)
            self.run(f'rm {tempPath}', sudo=False)
        else:
            self.sftp.get(remotePath, localPath)
        print(f"Downloaded {remotePath} -> {localPath}")

    def close(self) -> None:
        """Close SSH connection"""
        if self.sftp:
            self.sftp.close()
        self.client.close()


__all__ = ['SSHManager']
