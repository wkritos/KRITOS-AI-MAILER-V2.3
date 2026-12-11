import unittest
from unittest.mock import patch

import mailer


class FakeProcess:
    def __init__(self):
        self.stdout = None
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class ProxyManagerApiTests(unittest.TestCase):
    def setUp(self):
        self.client = mailer.app.test_client()
        self.old_server = mailer.engine.watch_server
        self.old_user = mailer.engine.watch_user
        self.old_running = mailer.engine.running
        mailer.engine.watch_server = "imap.test.example"
        mailer.engine.watch_user = "operator@example.test"
        mailer.engine.running = False
        with mailer.PROXY_JOB_LOCK:
            mailer.PROXY_JOB.update({
                "process": None,
                "status": "idle",
                "exit_code": None,
                "last_log_id": 0
            })
            mailer.PROXY_JOB["logs"].clear()

    def tearDown(self):
        mailer.engine.watch_server = self.old_server
        mailer.engine.watch_user = self.old_user
        mailer.engine.running = self.old_running
        with mailer.PROXY_JOB_LOCK:
            mailer.PROXY_JOB.update({
                "process": None,
                "status": "idle",
                "exit_code": None
            })
            mailer.PROXY_JOB["logs"].clear()

    def login(self, role="admin"):
        with self.client.session_transaction() as session:
            session["user_id"] = 1
            session["role"] = role
            session["username"] = "test-user"

    def test_proxy_manager_api_is_admin_only(self):
        self.login(role="user")
        response = self.client.get("/api/proxy/status")
        self.assertEqual(response.status_code, 403)

    def test_start_requires_authorization_and_caps_concurrency(self):
        self.login()
        response = self.client.post("/api/proxy/start", json={"authorized": False})
        self.assertEqual(response.status_code, 400)

        response = self.client.post(
            "/api/proxy/start",
            json={"authorized": True, "threads": 200, "target": 100, "timeout": 8},
        )
        self.assertEqual(response.status_code, 400)

    def test_start_launches_fixed_script_args_and_status_reports_running(self):
        self.login()
        process = FakeProcess()
        with patch.object(mailer.subprocess, "Popen", return_value=process) as popen:
            with patch.object(mailer, "Thread") as thread_class:
                response = self.client.post(
                    "/api/proxy/start",
                    json={"authorized": True, "threads": 5, "target": 50, "timeout": 6},
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "success")
        args, kwargs = popen.call_args
        self.assertEqual(args[0][0], mailer.sys.executable)
        self.assertIn("-u", args[0])
        self.assertIn("--server", args[0])
        self.assertEqual(args[0][args[0].index("--threads") + 1], "5")
        self.assertEqual(args[0][args[0].index("--target") + 1], "50")
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(kwargs["env"]["PYTHONIOENCODING"], "utf-8:backslashreplace")
        thread_class.return_value.start.assert_called_once()

        status = self.client.get("/api/proxy/status")
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.json["running"])
        self.assertEqual(status.json["server"], "imap.test.example")

    def test_stop_terminates_running_checker(self):
        self.login()
        process = FakeProcess()
        with mailer.PROXY_JOB_LOCK:
            mailer.PROXY_JOB["process"] = process
            mailer.PROXY_JOB["status"] = "running"

        response = self.client.post("/api/proxy/stop")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(process.terminated)
        self.assertEqual(response.json["job_status"], "stopping")


if __name__ == "__main__":
    unittest.main()
