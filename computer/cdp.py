"""Minimal Chrome DevTools Protocol client over --remote-debugging-pipe.

The browser reads commands on its fd 3 and writes replies and events on fd 4,
each a JSON message ending in NUL. A pipe needs no network port, so only this
process can drive the browser.
"""

import fcntl
import itertools
import json
import os
import threading


class CdpError(Exception):
    pass


class Chrome:
    def __init__(self, argv, env, log_path):
        commands_read, commands_write = os.pipe()
        replies_read, replies_write = os.pipe()
        log = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        null = os.open(os.devnull, os.O_RDONLY)
        # Move every source above fd 4 first so the dup2 calls below cannot clobber each other.
        high = [fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10) for fd in (null, log, commands_read, replies_write)]
        for fd in (null, log, commands_read, replies_write):
            os.close(fd)
        actions = [(os.POSIX_SPAWN_DUP2, high[0], 0), (os.POSIX_SPAWN_DUP2, high[1], 1),
                   (os.POSIX_SPAWN_DUP2, high[1], 2), (os.POSIX_SPAWN_DUP2, high[2], 3),
                   (os.POSIX_SPAWN_DUP2, high[3], 4)]
        try:
            self.pid = os.posix_spawnp(argv[0], argv, env, file_actions=actions, setsid=True)
        except BaseException:
            for fd in (commands_write, replies_read):
                os.close(fd)
            raise
        finally:
            for fd in high:
                os.close(fd)
        self.commands = commands_write
        self.replies = replies_read
        self.returncode = None
        self.ids = itertools.count(1)
        self.pending = {}
        self.write_lock = threading.Lock()
        self.listeners = []
        self.exited = threading.Event()
        self.reader_closed = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._reap, daemon=True).start()

    def alive(self):
        return not self.exited.is_set() and not self.reader_closed.is_set()

    def _reap(self):
        try:
            _, status = os.waitpid(self.pid, 0)
            self.returncode = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            self.returncode = -1
        self.exited.set()

    def _read(self):
        buffer = bytearray()
        failure = "The browser exited"
        try:
            while True:
                try:
                    chunk = os.read(self.replies, 1 << 20)
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                buffer += chunk
                while (end := buffer.find(b"\0")) >= 0:
                    try:
                        message = json.loads(buffer[:end])
                    except (TypeError, ValueError) as exc:
                        failure = f"Invalid DevTools response: {exc}"
                        return
                    del buffer[:end + 1]
                    try:
                        self._dispatch(message)
                    except Exception as exc:
                        failure = f"DevTools connection failed: {exc}"
                        return
        finally:
            self.reader_closed.set()
            for waiter in list(self.pending.values()):
                waiter[1] = {"error": {"message": failure}}
                waiter[0].set()

    def _dispatch(self, message):
        if "id" in message:
            waiter = self.pending.pop(message["id"], None)
            if waiter:
                waiter[1] = message
                waiter[0].set()
            return
        for listener in list(self.listeners):
            listener(message)

    def send(self, method, params=None, session=None, timeout=30):
        """Send one command and return its result, raising CdpError on failure."""
        wait = self.request(method, params, session)
        try:
            return wait(timeout)
        except CdpError:
            wait.cancel()
            raise

    def request(self, method, params=None, session=None):
        """Send one command without waiting; call the result with a timeout to get the reply."""
        if not self.alive():
            raise CdpError("The browser exited")
        number = next(self.ids)
        waiter = [threading.Event(), None]
        self.pending[number] = waiter
        message = {"id": number, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        data = json.dumps(message).encode() + b"\0"
        with self.write_lock:
            try:
                while data:
                    data = data[os.write(self.commands, data):]
            except OSError:
                self.pending.pop(number, None)
                raise CdpError("The browser exited") from None
        def wait(timeout):
            if not waiter[0].wait(timeout):
                raise CdpError(f"{method} timed out")
            self.pending.pop(number, None)
            reply = waiter[1]
            if "error" in reply:
                raise CdpError(reply["error"].get("message", str(reply["error"])))
            return reply.get("result", {})
        def cancel():
            self.pending.pop(number, None)
        wait.cancel = cancel
        return wait

    def expect(self, predicate):
        """Start watching for an event matching PREDICATE; call the result to wait for it.

        Register before triggering the action, so a fast event cannot be missed.
        """
        found = threading.Event()
        match = []

        def listener(message):
            if not match and predicate(message):
                match.append(message)
                found.set()

        self.listeners.append(listener)

        def cancel():
            if listener in self.listeners:
                self.listeners.remove(listener)

        def wait(timeout, keep=False):
            found.wait(timeout)
            if not keep:
                cancel()
            return match[0] if match else None
        wait.cancel = cancel
        return wait

    def close(self):
        if not self.exited.is_set():
            try:
                os.kill(self.pid, 15)
            except ProcessLookupError:
                pass
        if not self.exited.wait(5):
            try:
                os.kill(self.pid, 9)
            except ProcessLookupError:
                pass
            self.exited.wait(2)
        for fd in (self.commands, self.replies):
            try:
                os.close(fd)
            except OSError:
                pass
