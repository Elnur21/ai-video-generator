import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from studio import jobs
from studio.gpu import gpu_turn


def wait_until(condition, seconds=30):
    end = time.time() + seconds
    while not condition():
        if time.time() > end:
            raise AssertionError("timed out")
        time.sleep(0.05)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(jobs, "JOBS_DIR", Path(self.temp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temp.cleanup)
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def start(self, ram, count, run):
        patcher = mock.patch.object(jobs, "free_ram_gb", lambda: ram)
        patcher.start()
        self.addCleanup(patcher.stop)
        queue = jobs.JobQueue()
        # Cleanups run last-first: let every job write its final file before the folder goes away.
        self.addCleanup(wait_until, lambda: not queue.running)
        self.addCleanup(self.release.set)
        return queue, [queue.submit("test", f"job {n}", run) for n in range(count)]

    def test_at_most_five_run_together(self):
        queue, made = self.start(32, 7, lambda job: self.release.wait(30) and None)
        wait_until(lambda: len(queue.running) == 5)
        time.sleep(0.3)
        self.assertEqual([j.data["state"] for j in made].count("queued"), 2)
        self.release.set()
        wait_until(lambda: all(j.data["state"] == "done" for j in made))

    def test_low_ram_keeps_the_second_job_queued(self):
        queue, made = self.start(2, 2, lambda job: self.release.wait(30) and None)
        wait_until(lambda: "RAM" in made[1].data["message"])
        self.assertEqual(made[1].data["state"], "queued")
        self.release.set()
        wait_until(lambda: made[1].data["state"] == "done")

    def test_only_one_job_holds_the_gpu_and_a_waiting_one_can_be_cancelled(self):
        def run(job):
            with gpu_turn():
                self.release.wait(30)

        queue, made = self.start(32, 2, run)
        wait_until(lambda: made[1].data["message"] == "Waiting for the GPU...")
        queue.cancel(made[1].id)
        wait_until(lambda: made[1].data["state"] == "cancelled")
        self.assertEqual(made[0].data["state"], "running")
        self.release.set()
        wait_until(lambda: made[0].data["state"] == "done")


if __name__ == "__main__":
    unittest.main()
