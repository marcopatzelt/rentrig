"""Tests for the machine watchdog (onstart script builder), the laptop watchdog and the price/cap math.

No network: a small HTTP server on 127.0.0.1 stands in for the Vast API. Run with
`python3 -m unittest discover -s tests` from the repository root.
"""
import http.server
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "rentrig" / "scripts" / "rentrig.py"
_home = tempfile.mkdtemp(prefix="rentrig-test-home-")
os.environ["RENTRIG_HOME"] = _home  # never touch the real ~/.rentrig
_spec = importlib.util.spec_from_file_location("rentrig", SCRIPT)
rentrig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rentrig)

FAKE_KEY = "k-test-not-a-real-key"


class FakeVast:
    """Records DELETE requests and answers like Vast does on success."""

    def __init__(self):
        self.calls = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_DELETE(self):
                outer.calls.append({"path": self.path, "auth": self.headers.get("Authorization")})
                body = b'{"success": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait(self, n=1, timeout=25):
        end = time.time() + timeout
        while len(self.calls) < n and time.time() < end:
            time.sleep(0.2)
        return self.calls

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def run_shell(script, env, shell="sh", path=None):
    e = {"HOME": env.get("HOME", "/tmp"), "PATH": path or os.environ["PATH"], **env}
    return subprocess.run([shell, "-c", script], env=e, capture_output=True, text=True, timeout=30)


def watchdog_pids(root):
    """Live processes running the watchdog under this test root."""
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                cmd = Path(f"/proc/{p}/cmdline").read_bytes().decode(errors="replace")
            except OSError:
                continue
            if f"{root}/watchdog.sh" in cmd:
                out.append(int(p))
    return out


def kill_watchdogs(root):
    for pid in watchdog_pids(root):
        try:
            os.kill(pid, 15)
        except OSError:
            pass


class OnstartBuilder(unittest.TestCase):
    D = 1795900000

    def test_arms_watchdog_first_with_the_absolute_deadline(self):
        s = rentrig.onstart_script(self.D)
        self.assertTrue(s.startswith("mkdir -p /opt/rentrig && cat > /opt/rentrig/watchdog.sh."))
        start = s.index(f"setsid nohup bash /opt/rentrig/watchdog.sh {self.D} onstart")
        self.assertLess(start, s.index("touch /root/.no_auto_tmux"), "the watchdog must start before anything else")
        self.assertIn("https://console.vast.ai/api/v0/instances/$ID/", s)
        self.assertIn("CONTAINER_API_KEY", s)

    def test_float_deadline_becomes_whole_seconds(self):
        self.assertIn(" 1795900000 onstart", rentrig.onstart_script(1795900000.9))

    def test_no_account_key_and_no_placeholders_left(self):
        s = rentrig.onstart_script(self.D) + rentrig.arm_script(self.D, "ssh", iid=7)
        self.assertNotIn("VAST_API_KEY", s)
        self.assertNotIn("vast_api_key", s)
        for marker in ("__ROOT__", "__API__", "__DEADLINE__", "__SOURCE__", "__WATCHDOG__"):
            self.assertNotIn(marker, s)

    def test_key_goes_through_stdin_or_env_never_argv(self):
        s = rentrig.onstart_script(self.D)
        self.assertIn("curl -s -m 30 -K - -X DELETE", s)
        self.assertNotIn('-H "Authorization', s)

    def test_shell_syntax(self):
        for shell in ("sh", "bash"):
            if shutil.which(shell):
                for script in (rentrig.onstart_script(self.D), rentrig.arm_script(self.D, "ssh", iid=7)):
                    r = subprocess.run([shell, "-n", "-c", script], capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run(["bash", "-n", "-c", rentrig.WATCHDOG.replace("__ROOT__", "/x").replace("__API__", "http://x")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_ssh_arm_pins_the_instance_id(self):
        s = rentrig.arm_script(self.D, "ssh", iid=63017453)
        self.assertTrue(s.startswith("mkdir -p /opt/rentrig && echo 63017453 > /opt/rentrig/instance_id\n"))
        self.assertIn(f"watchdog.sh {self.D} ssh", s)

    def test_rejects_unknown_source_and_marker_in_body(self):
        with self.assertRaises(ValueError):
            rentrig.arm_script(self.D, "boot; rm -rf /")
        old = rentrig.WATCHDOG
        try:
            rentrig.WATCHDOG = old + "\nRENTRIG_EOF\n"
            with self.assertRaises(ValueError):
                rentrig.onstart_script(self.D)
        finally:
            rentrig.WATCHDOG = old

    def test_onstart_fits_vast_limit(self):
        self.assertLess(len(rentrig.onstart_script(self.D)), 4000)


class ParseArmed(unittest.TestCase):
    def test_armed(self):
        st = rentrig.parse_armed("armed 1795868300 by=onstart deadline=1795868600 id=63017453 key=yes\nboot 1795868260\n")
        self.assertEqual(st["at"], 1795868300)
        self.assertEqual(st["boot"], 1795868260)
        self.assertEqual((st["by"], st["deadline"], st["id"], st["key"]), ("onstart", "1795868600", "63017453", "yes"))

    def test_status_command_runs(self):
        root = tempfile.mkdtemp(prefix="rentrig-status-")
        try:
            (Path(root) / "armed").write_text("armed 5 by=ssh deadline=9 id=1 key=yes\n")
            r = run_shell(rentrig.ARMED_STATUS.replace("__ROOT__", root), {})
            st = rentrig.parse_armed(r.stdout)
            self.assertEqual((st["at"], st["by"]), (5, "ssh"))
            self.assertTrue(0 < st["boot"] <= time.time() + 1, r.stdout + r.stderr)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_not_armed_or_garbage(self):
        self.assertIsNone(rentrig.parse_armed("not armed\nboot 12\n")["at"])
        self.assertEqual(rentrig.parse_armed("")["at"], None)
        self.assertIsNone(rentrig.parse_armed("armed soon\nboot x")["at"])


class MachineWatchdogRuns(unittest.TestCase):
    """Runs the real arm script locally against a fake Vast API."""

    def setUp(self):
        self.api = FakeVast()
        self.root = tempfile.mkdtemp(prefix="rentrig-machine-")
        self.env = {"CONTAINER_ID": "4242", "CONTAINER_API_KEY": FAKE_KEY}

    def tearDown(self):
        kill_watchdogs(self.root)
        self.api.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def armed(self):
        return rentrig.parse_armed((Path(self.root) / "armed").read_text())

    def test_deletes_itself_at_the_deadline(self):
        deadline = int(time.time()) + 2
        r = run_shell(rentrig.arm_script(deadline, "test", root=self.root, api=self.api.url), self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.api.wait()
        self.assertGreaterEqual(time.time(), deadline)
        self.assertEqual(calls[0], {"path": "/api/v0/instances/4242/", "auth": f"Bearer {FAKE_KEY}"})
        st = self.armed()
        self.assertEqual((st["by"], st["deadline"], st["id"], st["key"]), ("test", str(deadline), "4242", "yes"))
        log = (Path(self.root) / "watchdog.log").read_text()
        self.assertIn("deadline reached, deleting instance 4242", log)
        self.assertNotIn(FAKE_KEY, log + (Path(self.root) / "armed").read_text())

    def test_deadline_in_the_past_deletes_at_once(self):
        t = time.time()
        run_shell(rentrig.arm_script(int(t) - 60, "test", root=self.root, api=self.api.url), self.env)
        self.assertTrue(self.api.wait())
        self.assertLess(time.time() - t, 10)

    def test_second_arm_keeps_the_first_watchdog(self):
        deadline = int(time.time()) + 300
        for source in ("onstart", "ssh"):
            r = run_shell(rentrig.arm_script(deadline, source, root=self.root, api=self.api.url), self.env)
            self.assertEqual(r.returncode, 0, r.stderr)
            time.sleep(1)
        pid = (Path(self.root) / "watchdog.pid").read_text().strip()
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().decode()
        self.assertIn("watchdog.sh", cmd)
        self.assertNotIn(FAKE_KEY, cmd)
        self.assertEqual(self.armed()["by"], "onstart")
        log = (Path(self.root) / "watchdog.log").read_text()
        self.assertEqual(log.count("arm request"), 2)
        self.assertEqual(log.count("armed by"), 1)
        self.assertEqual(watchdog_pids(self.root), [int(pid)])

    def test_stale_pid_file_does_not_block_arming(self):
        (Path(self.root) / "watchdog.pid").write_text(f"{os.getpid()}\n")  # alive, but not a watchdog
        run_shell(rentrig.arm_script(int(time.time()) + 1, "onstart", root=self.root, api=self.api.url), self.env)
        self.assertTrue(self.api.wait())

    def test_pinned_instance_id_wins(self):
        run_shell(rentrig.arm_script(int(time.time()) + 1, "ssh", iid=77, root=self.root, api=self.api.url), self.env)
        self.assertEqual(self.api.wait()[0]["path"], "/api/v0/instances/77/")

    def test_no_key_is_reported(self):
        env = {"CONTAINER_ID": "4242"}
        run_shell(rentrig.arm_script(int(time.time()) + 300, "test", root=self.root, api=self.api.url), env)
        time.sleep(1)
        self.assertEqual(self.armed()["key"], "no")

    def test_python_fallback_without_curl(self):
        tools = ["sh", "bash", "mkdir", "cat", "chmod", "mv", "setsid", "nohup", "date", "tr", "sed", "head", "grep",
                 "sleep", "seq", "python3"]
        bindir = Path(self.root + "-bin")
        bindir.mkdir()
        try:
            for t in tools:
                found = shutil.which(t)
                self.assertTrue(found, t)
                (bindir / t).symlink_to(found)
            run_shell(rentrig.arm_script(int(time.time()) + 1, "test", root=self.root, api=self.api.url), self.env,
                      path=str(bindir))
            calls = self.api.wait()
            self.assertEqual(calls[0], {"path": "/api/v0/instances/4242/", "auth": f"Bearer {FAKE_KEY}"})
        finally:
            shutil.rmtree(bindir, ignore_errors=True)


class LaptopWatchdog(unittest.TestCase):
    def setUp(self):
        self.clock = [1000.0]
        self.booked, self.destroyed = [], []
        self.saved = {n: getattr(rentrig, n) for n in ("time", "gone", "book", "destroy", "rentals")}
        rentrig.time = types.SimpleNamespace(time=lambda: self.clock[0], sleep=self.sleep, strftime=time.strftime)
        rentrig.rentals = lambda: {}
        rentrig.book = lambda iid, why: self.booked.append((iid, why))
        rentrig.destroy = lambda iid, why: self.destroyed.append((iid, why))

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(rentrig, n, v)

    def sleep(self, s):
        self.clock[0] += s

    def test_machine_deleted_itself(self):
        rentrig.gone = lambda iid: self.clock[0] >= 1012  # gone a few seconds after the deadline
        rentrig.watchdog(5, 1010, 30)
        self.assertEqual(self.booked, [(5, "deadline reached (machine watchdog)")])
        self.assertEqual(self.destroyed, [])
        self.assertLess(self.clock[0], 1010 + 30)

    def test_machine_still_there_after_grace(self):
        rentrig.gone = lambda iid: False
        rentrig.watchdog(5, 1010, 30)
        self.assertEqual(self.destroyed, [(5, "deadline reached (laptop watchdog)")])
        self.assertGreaterEqual(self.clock[0], 1040)

    def test_api_errors_count_as_not_gone(self):
        def broken(iid):
            raise rentrig.VastError("down")
        rentrig.gone = broken
        rentrig.watchdog(5, 1010, 30)
        self.assertEqual(self.destroyed, [(5, "deadline reached (laptop watchdog)")])

    def test_already_destroyed_by_command(self):
        rentrig.rentals = lambda: {5: {"end": 1005}}
        rentrig.gone = lambda iid: True
        rentrig.watchdog(5, 1010, 30)
        self.assertEqual((self.booked, self.destroyed), ([], []))


class PriceAndCap(unittest.TestCase):
    c = dict(rentrig.DEFAULTS)

    def args(self, **kw):
        base = {"cap": 0.15, "minutes": 6, "count": 1, "max_price": None}
        return types.SimpleNamespace(**{**base, **kw})

    def test_cap_spread_over_minutes_and_grace(self):
        self.assertAlmostEqual(rentrig.max_price_total(self.args(cap=0.05), self.c), 0.05 * 60 / 6.5)

    def test_max_price_flag(self):
        self.assertEqual(rentrig.max_price_total(self.args(max_price=0.5), self.c), 0.5)
        self.assertEqual(rentrig.max_price_total(self.args(max_price=0.5, count=2, cap=5), self.c), 1.0)

    def test_flag_never_above_config_limit(self):
        self.assertEqual(rentrig.max_price_total(self.args(max_price=9, cap=5), self.c), 1.0)

    def test_worst_case_includes_grace(self):
        r = {"dph": 0.36, "start": 0, "deadline": 360, "grace_s": 30}
        self.assertAlmostEqual(rentrig.worst(r), 0.36 * 390 / 3600)
        self.assertEqual(rentrig.worst({"end": 1, "cost_usd": 0.02}), 0.02)


if __name__ == "__main__":
    unittest.main()
