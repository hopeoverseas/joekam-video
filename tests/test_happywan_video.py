import contextlib
import http.server
import importlib.util
import io
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "happywan_video.py"
SPEC = importlib.util.spec_from_file_location("happywan_video", SCRIPT)
client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client)


class FakeResponse:
    def __init__(self, value, content_type="application/json"):
        raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.body = io.BytesIO(raw)
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.body.close()

    def read(self, size):
        return self.body.read(size)


class HappyWanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.request = self.root / "request.json"
        self.task = self.root / "task.json"
        self.output = self.root / "video.mp4"

    def write_request(self, payload):
        self.request.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def run_command(self, args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = client.main(args)
        return result, stdout.getvalue(), stderr.getvalue()

    def submit_args(self):
        return ["submit", "--request", str(self.request), "--workspace-id", "workspace-123",
                "--region", "cn-beijing", "--task-file", str(self.task)]

    def test_offline_preview_accepts_common_modes_and_hides_private_inputs(self):
        image = {"type": "reference_image", "url": "https://assets.example.com/photo.png?secret=private"}
        video = {"type": "reference_video", "url": "https://assets.example.com/source.mp4"}
        variants = [
            {"input": {"prompt": "private product details"}},
            {"input": {"media": [{"type": "first_frame", "url": "https://assets.example.com/start.png"},
                                  {"type": "last_frame", "url": "https://assets.example.com/end.png"}]}},
            {"input": {"media": [image, video]}, "parameters": {"reference_task_type": "reference"}},
            {"input": {"media": [video]}, "parameters": {"reference_task_type": "edit", "duration": -1}},
            {"input": {"media": [video]}, "parameters": {"reference_task_type": "extend", "duration": 5}},
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                self.write_request({"model": "happywan", **variant})
                with mock.patch.object(client, "open_request") as network:
                    code, output, _ = self.run_command(["preview", "--request", str(self.request)])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(output)["model"], "happywan")
                self.assertNotIn("private product details", output)
                self.assertNotIn("secret=private", output)
                network.assert_not_called()

    def test_invalid_requests_rejected_before_network(self):
        frames = [{"type": "first_frame", "url": "https://example.com/a.png"}]
        image = {"type": "reference_image", "url": "https://example.com/b.png"}
        video = {"type": "reference_video", "url": "https://example.com/v.mp4"}
        requests = [
            {"model": "unknown", "input": {"prompt": "hello"}},
            {"model": "happywan", "input": {}},
            {"model": "happywan", "input": {"prompt": " "}},
            {"model": "happywan", "input": {"prompt": "x" * 25001}},
            {"model": "happywan", "input": {"media": frames + [image]}},
            {"model": "happywan", "input": {"media": [image] * 51}},
            {"model": "happywan", "input": {"media": [{"type": [], "url": "https://example.com"}]}},
            {"model": "happywan", "input": {"media": [{"type": "first_frame", "url": "https://127.0.0.1/a"}]}},
            {"model": "happywan", "input": {"media": [video]}, "parameters": {"reference_task_type": "edit", "duration": 5}},
            {"model": "happywan", "input": {"media": [video, image]}, "parameters": {"reference_task_type": "extend"}},
            {"model": "happywan", "input": {"prompt": "test"}, "parameters": {"duration": True}},
            {"model": "happywan", "input": {"prompt": "test"}, "parameters": {"resolution": "720p"}},
            {"model": "happywan", "input": {"prompt": "test"}, "parameters": {"seed": 1}},
        ]
        for payload in requests:
            with self.subTest(payload=payload):
                self.write_request(payload)
                with mock.patch.object(client, "open_request") as network:
                    code, _, _ = self.run_command(["preview", "--request", str(self.request)])
                self.assertEqual(code, 1)
                network.assert_not_called()

    def test_submit_uses_official_endpoint_and_private_record(self):
        self.write_request({"model": "happywan-prime", "input": {"prompt": "private campaign"},
                            "parameters": {"resolution": "720P", "duration": 5, "audio": False}})
        response = FakeResponse({"output": {"task_id": "task-123", "task_status": "PENDING"}})
        with mock.patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-secret"}), mock.patch.object(
            client, "open_request", return_value=response
        ) as network:
            code, output, _ = self.run_command(self.submit_args())
        self.assertEqual(code, 0)
        sent = network.call_args.args[0]
        self.assertEqual(sent.full_url, "https://workspace-123.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/video-generation/video-synthesis")
        self.assertEqual(sent.get_header("Authorization"), "Bearer test-secret")
        self.assertEqual(sent.get_header("X-dashscope-async"), "enable")
        self.assertEqual(json.loads(sent.data)["model"], "happywan-prime")
        self.assertEqual(json.loads(output)["task_id"], "task-123")
        record = self.task.read_text()
        self.assertNotIn("test-secret", record)
        self.assertNotIn("private campaign", record)
        self.assertEqual(stat.S_IMODE(self.task.stat().st_mode), 0o600)

    def test_status_saves_result_without_exposing_signed_url(self):
        self.task.write_text(json.dumps({"provider": "Alibaba Cloud Model Studio", "workspace": "workspace-123",
                                         "region": "cn-beijing", "task_id": "task-123", "status": "PENDING", "format": "mp4"}))
        response = FakeResponse({"output": {"task_id": "task-123", "task_status": "SUCCEEDED",
                                             "video_url": "https://cdn.example.com/result.mp4?signature=private",
                                             "last_frame_url": "https://cdn.example.com/frame.jpg"}})
        with mock.patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-secret"}), mock.patch.object(
            client, "open_request", return_value=response
        ) as network:
            code, output, _ = self.run_command(["status", "--task-file", str(self.task)])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output)["video_ready"])
        self.assertTrue(json.loads(output)["last_frame_ready"])
        self.assertNotIn("signature=private", output)
        self.assertIn("signature=private", self.task.read_text())
        self.assertEqual(network.call_args.args[0].full_url,
                         "https://workspace-123.cn-beijing.maas.aliyuncs.com/api/v1/tasks/task-123")

    def test_timeout_preserves_unconfirmed_record_without_retry(self):
        self.write_request({"model": "happywan", "input": {"prompt": "A product spins."}})
        with mock.patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-secret"}), mock.patch.object(
            client, "open_request", side_effect=TimeoutError()
        ) as network:
            code, _, err = self.run_command(self.submit_args())
        self.assertEqual(code, 1)
        self.assertIn("勿自动重复提交", err)
        self.assertEqual(json.loads(self.task.read_text())["status"], "submission_unconfirmed")
        network.assert_called_once()
        with mock.patch.object(client, "open_request") as network:
            code, _, _ = self.run_command(["status", "--task-file", str(self.task)])
        self.assertEqual(code, 1)
        network.assert_not_called()

    def test_existing_task_is_never_overwritten(self):
        self.write_request({"model": "happywan", "input": {"prompt": "A product spins."}})
        self.task.write_text("user record")
        with mock.patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-secret"}), mock.patch.object(client, "open_request") as network:
            code, _, _ = self.run_command(self.submit_args())
        self.assertEqual(code, 1)
        self.assertEqual(self.task.read_text(), "user record")
        network.assert_not_called()

    def test_invalid_workspace_never_triggers_network(self):
        self.write_request({"model": "happywan", "input": {"prompt": "A product spins."}})
        args = self.submit_args()
        args[args.index("--workspace-id") + 1] = "evil.example.com"
        with mock.patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-secret"}), mock.patch.object(client, "open_request") as network:
            code, _, _ = self.run_command(args)
        self.assertEqual(code, 1)
        self.assertFalse(self.task.exists())
        network.assert_not_called()

    def completed_record(self):
        self.task.write_text(json.dumps({"provider": "Alibaba Cloud Model Studio", "workspace": "workspace-123",
                                         "region": "cn-beijing", "task_id": "task-123", "status": "SUCCEEDED",
                                         "format": "mp4", "video_url": "https://cdn.example.com/result.mp4",
                                         "last_frame_url": "https://cdn.example.com/frame.jpg"}))

    def test_download_does_not_send_key_and_preserves_output(self):
        self.completed_record()
        video = b"\x00\x00\x00\x18ftypmp42" + bytes(64)
        with mock.patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-secret"}), mock.patch.object(
            client, "open_request", return_value=FakeResponse(video, "video/mp4")
        ) as network:
            code, _, _ = self.run_command(["download", "--task-file", str(self.task), "--output", str(self.output)])
        self.assertEqual(code, 0)
        self.assertEqual(self.output.read_bytes(), video)
        self.assertIsNone(network.call_args.args[0].get_header("Authorization"))
        with mock.patch.object(client, "open_request") as network:
            code, _, _ = self.run_command(["download", "--task-file", str(self.task), "--output", str(self.output)])
        self.assertEqual(code, 1)
        self.assertEqual(self.output.read_bytes(), video)
        network.assert_not_called()

    def test_last_frame_download_and_invalid_content(self):
        self.completed_record()
        frame = self.root / "frame.jpg"
        jpeg = b"\xff\xd8\xff" + bytes(20)
        with mock.patch.object(client, "open_request", return_value=FakeResponse(jpeg, "image/jpeg")):
            code, _, _ = self.run_command(["download", "--task-file", str(self.task), "--asset", "last-frame", "--output", str(frame)])
        self.assertEqual(code, 0)
        self.assertEqual(frame.read_bytes(), jpeg)
        with mock.patch.object(client, "open_request", return_value=FakeResponse(b"<html>expired</html>", "text/html")):
            code, _, _ = self.run_command(["download", "--task-file", str(self.task), "--output", str(self.output)])
        self.assertEqual(code, 1)
        self.assertFalse(self.output.exists())

    def test_status_does_not_overwrite_concurrently_modified_record(self):
        self.completed_record()
        def change_record(*args, **kwargs):
            self.task.write_text("user changed this")
            return FakeResponse({"output": {"task_id": "task-123", "task_status": "RUNNING"}})
        with mock.patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-secret"}), mock.patch.object(
            client, "open_request", side_effect=change_record
        ):
            code, _, _ = self.run_command(["status", "--task-file", str(self.task)])
        self.assertEqual(code, 1)
        self.assertEqual(self.task.read_text(), "user changed this")

    def test_submit_and_status_over_local_http(self):
        seen = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.command, self.path, self.headers.get("Authorization"),
                             self.headers.get("X-DashScope-Async"), json.loads(body)))
                self.reply({"output": {"task_id": "local-task", "task_status": "PENDING"}})
            def do_GET(self):
                seen.append((self.command, self.path, self.headers.get("Authorization")))
                self.reply({"output": {"task_id": "local-task", "task_status": "SUCCEEDED",
                                       "video_url": "https://cdn.example.com/result.mp4"}})
            def reply(self, payload):
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, format, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.write_request({"model": "happywan", "input": {"prompt": "A product rotates."}})
        try:
            with mock.patch.object(client, "endpoint", return_value=f"http://127.0.0.1:{server.server_port}"), mock.patch.dict(
                os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1", "DASHSCOPE_API_KEY": "test-secret"}
            ):
                code, _, _ = self.run_command(self.submit_args())
                self.assertEqual(code, 0)
                code, output, _ = self.run_command(["status", "--task-file", str(self.task)])
                self.assertEqual(code, 0)
                self.assertTrue(json.loads(output)["video_ready"])
        finally:
            server.shutdown()
            worker.join(timeout=3)
            server.server_close()
        self.assertEqual(seen[0][:4], ("POST", "/services/aigc/video-generation/video-synthesis", "Bearer test-secret", "enable"))
        self.assertEqual(seen[1], ("GET", "/tasks/local-task", "Bearer test-secret"))

    def test_no_authorization_forwarding_on_redirect(self):
        seen = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/other")
                self.end_headers()
            def log_message(self, format, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                with self.assertRaises(client.ServiceError):
                    client.json_call("POST", f"http://127.0.0.1:{server.server_port}/start", "test-secret", b"{}")
        finally:
            server.shutdown()
            worker.join(timeout=3)
            server.server_close()
        self.assertEqual(seen, ["/start"])


if __name__ == "__main__":
    unittest.main()
