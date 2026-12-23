"""Owns the single rclone process and talks to it over a private socket."""
import http.client, json, os, shutil, socket, subprocess, threading, time
from collections import deque
from pathlib import Path
from .errors import ErrorKind, RcloneError, classify

class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)

class Rclone:
    def __init__(self, binary, config, runtime_dir, config_pass, cache_dir=None):
        self.binary, self.config = str(binary), Path(config)
        self.runtime_dir, self.config_pass = Path(runtime_dir), config_pass
        self.cache_dir = cache_dir
        self.socket_path = self.runtime_dir / "rclone.sock"
        self._job, self._stopping = None, False
        self.keep_going = lambda: None      # called during a two-way sync; returns a reason to stop
        self.blocked = False          # set once Apple rejects the sign-in, so nothing keeps asking
        self.on_auth = lambda: None
        self._process = None
        self._start_lock, self._sync_lock = threading.Lock(), threading.Lock()
        self._log, self._log_count = deque(maxlen=2000), 0
        self._log_lock = threading.Lock()

    @property
    def pid(self):
        return self._process.pid if self._process else None

    def start(self):
        with self._start_lock:
            if self._process and self._process.poll() is None:
                return
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            self.runtime_dir.chmod(0o700)
            self.config.parent.mkdir(parents=True, exist_ok=True)
            self.socket_path.unlink(missing_ok=True)
            env = {k: v for k, v in os.environ.items() if not k.startswith("RCLONE_")}
            env["RCLONE_CONFIG_PASS"] = self.config_pass
            args = [self.binary, "rcd", "--rc-no-auth", "--rc-addr", f"unix://{self.socket_path}",
                    "--config", str(self.config), "--ask-password=false", "--color", "NEVER",
                    "--retries", "1", "--contimeout", "20s",
                    # Over HTTP/2, iCloud can announce that it's closing the connection while a file is going up,
                    # and rclone can't send that file again. Without it, syncing is as fast.
                    "--disable-http2"]
            if self.cache_dir:
                args += ["--cache-dir", str(self.cache_dir)]
            self._process = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                             text=True, errors="replace")
            threading.Thread(target=self._read_log, args=(self._process,), daemon=True).start()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if self._process.poll() is not None:
                    break
                try:
                    # Setting only the environment variable leaves a new config unencrypted.
                    status, _ = self._post("config/unlock", {"configPassword": self.config_pass}, 5)
                    if status == 200:
                        return
                    break
                except OSError:
                    time.sleep(0.05)
            self._kill()
            raise RcloneError(ErrorKind.OTHER, "rclone did not start: " + self._log_since(0))

    def stop(self):
        with self._start_lock:
            self._kill()

    def _kill(self):
        if self._process and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(15)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()

    def _read_log(self, process):
        with process.stderr:
            for line in process.stderr:
                with self._log_lock:
                    self._log.append(line)
                    self._log_count += 1

    def _log_since(self, mark):
        with self._log_lock:
            new = min(self._log_count - mark, len(self._log))
            return "".join(list(self._log)[len(self._log) - new:]) if new > 0 else ""

    def _post(self, command, params, timeout):
        conn = _UnixConnection(self.socket_path, timeout)
        try:
            conn.request("POST", "/" + command, json.dumps(params), {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read() or b"{}")
        finally:
            conn.close()

    def call(self, command, params, timeout=300):
        """Run one command. sync/ commands may take as long as they need; two-way syncs run one at a time."""
        if self.config_pass is None:
            raise ValueError("Unlock your keyring to continue.")
        if self.blocked and not command.startswith("config/"):
            raise RcloneError(ErrorKind.AUTH, "trust token expired")
        try:
            return self._route(command, params, timeout)
        except RcloneError as e:
            if e.kind is ErrorKind.AUTH and not command.startswith("config/"):
                self.on_auth()
            raise

    def stop_sync(self):
        """End a running two-way sync. It carries on from its last good record next time."""
        self._stopping, job = True, self._job
        if job is not None:
            try:
                self._call("job/stop", {"jobid": job}, 30)
            except RcloneError:
                pass        # it had just finished

    def progress(self):
        """How far a running two-way sync has got, or None."""
        job = self._job
        if job is None:
            return None
        s = self._call("core/stats", {"group": f"job/{job}"}, 10)
        return {"done": s["transfers"], "files": s["totalTransfers"], "bytes_done": s["bytes"], "bytes": s["totalBytes"],
                "seconds_left": s["eta"], "listed": s.get("listed", 0),
                "steps": s.get("checks", 0) + s.get("deletes", 0) + s.get("renames", 0),
                "current": [t["name"] for t in s.get("transferring") or []][:5]}

    def allow_sync(self):
        self._stopping = False

    def forget_session(self):
        """rclone 1.76.1 can reuse an ended session from its cache. Without the cache it signs in again by itself."""
        self.stop()
        if self.cache_dir:
            shutil.rmtree(self.cache_dir, ignore_errors=True)

    def _route(self, command, params, timeout):
        if not command.startswith("sync/"):
            return self._call(command, params, timeout)
        if command != "sync/bisync":
            return self._call_job(command, params)
        with self._sync_lock:
            try:
                return self._call_job(command, params, stoppable=True)
            finally:
                self._count_changes()
                self._job = None

    changes = (0, 0)    # (files copied, files deleted) by two-way syncs since the caller last reset it

    def _count_changes(self):
        try:
            s = self._call("core/stats", {"group": f"job/{self._job}"}, 10) if self._job is not None else {}
        except RcloneError:
            return
        self.changes = (self.changes[0] + s.get("transfers", 0), self.changes[1] + s.get("deletes", 0))

    def _call(self, command, params, timeout):
        self.start()
        mark = self._log_count
        try:
            status, body = self._post(command, params, timeout)
        except (OSError, http.client.HTTPException) as e:
            raise RcloneError(ErrorKind.OTHER, f"rclone stopped responding ({type(e).__name__})") from None
        if status != 200:
            self._raise(str(body.get("error", status)), mark)
        return body

    def _call_job(self, command, params, stoppable=False):
        self.start()
        if stoppable and self._stopping:
            raise RcloneError(ErrorKind.OTHER, "stopped")
        mark = self._log_count
        job = self._call(command, {**params, "_async": True}, 60)["jobid"]
        if stoppable:
            self._job = job
            if self._stopping:
                self.stop_sync()
        delay = 0.05
        while True:
            state = self._call("job/status", {"jobid": job}, 60)
            if state["finished"]:
                break
            reason = stoppable and self.keep_going()
            if reason:
                self._call("job/stop", {"jobid": job}, 30)
                raise RcloneError(ErrorKind.OTHER, reason)
            time.sleep(delay)
            delay = min(delay * 1.5, 1)
        if not state["success"]:
            self._raise(state["error"], mark)
        return state.get("output") or {}

    def _raise(self, error, mark):
        kind = classify(error)
        log = ""
        if kind is ErrorKind.OTHER:
            time.sleep(0.1)
            log = self._log_since(mark)
            kind = classify(log)
        raise RcloneError(kind, (error + "\n" + log).strip())
