"""Failures that must be reported or survived. No Ollama, ComfyUI or GPU is needed."""
import http.client
import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import app
from studio import jobs, server


class ServiceErrorTests(unittest.TestCase):
    def test_the_reason_ollama_gives_is_shown(self):
        refused = urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b'{"error":"model not found"}'))
        with mock.patch("urllib.request.urlopen", side_effect=refused), self.assertRaisesRegex(RuntimeError, "model not found"):
            app._read_json("http://ollama")

    def test_a_dropped_connection_is_a_service_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=http.client.RemoteDisconnected("bye")):
            with self.assertRaisesRegex(RuntimeError, "Could not reach ComfyUI"):
                app._comfy_json("/system_stats")

    def test_a_finished_prompt_without_files_fails_at_once(self):
        history = {"p": {"status": {"status_str": "success", "completed": True}, "outputs": {}}}
        with mock.patch.object(app, "_comfy_json", side_effect=[{"prompt_id": "p"}, history]):
            with self.assertRaisesRegex(RuntimeError, "without saving"):
                app._run_prompt({}, "the clip", "save", "images")

    def test_a_missing_studio_node_is_explained(self):
        stats = {"devices": [{"type": "cuda", "vram_total": 1}]}
        with mock.patch.object(app, "missing_model_files", return_value=[]), \
                mock.patch.object(app, "_comfy_json", side_effect=[stats, {}]), \
                self.assertRaisesRegex(RuntimeError, "run start.ps1"):
            app.require_video_generator()


class RenderCleanupTests(unittest.TestCase):
    def test_only_this_shots_frames_leave_the_comfyui_output_folder(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(app, "ROOT", Path(temp)):
            output = Path(temp) / "ComfyUI" / "output"
            (Path(temp) / "ComfyUI" / "input").mkdir(parents=True)
            output.mkdir()
            for name in ("a.latent", "mine.png", "other.png"):
                (output / name).write_bytes(b"x")
            workflow = app.build_video_workflow({"title": "T", "characters": [{"appearance": ""}]}, {"visual": "Runs."}, 0)
            replies = [[{"filename": "a.latent"}], [{"filename": "mine.png", "subfolder": "", "type": "output"}]]
            with mock.patch.object(app, "_run_prompt", side_effect=replies), mock.patch.object(app, "_free_comfy_memory"), \
                    mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b"frame")):
                frames = app._render_frames(workflow, "shot", Path(temp) / "frames")
            self.assertEqual(frames[0].read_bytes(), b"frame")
            self.assertEqual([p.name for p in output.iterdir()], ["other.png"])


class QueueSurvivalTests(unittest.TestCase):
    def test_a_save_error_neither_leaks_a_slot_nor_stops_the_queue(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(jobs, "JOBS_DIR", Path(temp)), \
                mock.patch.object(jobs, "free_ram_gb", lambda: 32), mock.patch("traceback.print_exc"), \
                mock.patch("threading.excepthook"):
            queue = jobs.JobQueue()
            broken = jobs.Job("test", "broken", lambda job: None)
            broken.save = mock.Mock(side_effect=PermissionError("locked"))
            with queue.changed:
                queue.jobs[broken.id] = broken
                queue.waiting.append(broken)
            after = queue.submit("test", "after", lambda job: None)
            end = time.time() + 20
            while (after.data["state"] != "done" or queue.running) and time.time() < end:
                time.sleep(0.05)
            self.assertEqual((broken.data["state"], after.data["state"], queue.running), ("error", "done", set()))


class UploadTests(unittest.TestCase):
    def test_a_refused_upload_still_gets_the_reason(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(server, "DATASETS", Path(temp)), \
                mock.patch.object(server.Handler, "log_message"):
            folder = Path(temp) / "audio-x"
            (folder / "raw").mkdir(parents=True)
            (folder / "dataset.json").write_text('{"kind": "audios"}', encoding="utf-8")
            web = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            threading.Thread(target=web.serve_forever, daemon=True).start()
            try:
                for _ in range(5):
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{web.server_address[1]}/api/datasets/audio-x/files?name=notes.txt",
                        b"x" * 10_000_000, {"X-Studio": "1"})
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(request, timeout=20)
                    self.assertIn("Unsupported file type", json.loads(caught.exception.read())["error"])
                self.assertEqual(list((folder / "raw").iterdir()), [])
            finally:
                web.shutdown()
                web.server_close()


if __name__ == "__main__":
    unittest.main()
