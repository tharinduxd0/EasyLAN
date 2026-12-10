import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from easylan_app.core import CHUNK, Cancelled, Config
from easylan_app.gui import App
from easylan_app.network import Client, Server
from easylan_app.transfers import Job, run_get, run_send, with_retry


class PauseAfterChunkJob(Job):
    def __init__(self, kind, name):
        super().__init__(kind, name)
        self.pause_reached = threading.Event()
        self._did_pause = False

    def report_progress(self, current):
        super().report_progress(current)
        if current >= CHUNK and not self._did_pause:
            self._did_pause = True
            self.pause()
            self.pause_reached.set()


class TransferPauseTests(unittest.TestCase):
    def make_client_server(self, root, shared=None):
        sender = Config(root / "sender")
        receiver = Config(root / "receiver")
        sender.name = "Source PC"
        sender.code = "123456"
        receiver.code = sender.code
        receiver.recv_dir = str(root / "received")
        receiver.shared = [str(shared)] if shared else []
        receiver.save()
        server = Server(receiver, port=0)
        server.start()
        self.addCleanup(server.sock.close)
        client = Client(sender, "127.0.0.1", server.sock.getsockname()[1], sender.code)
        return client, server

    @staticmethod
    def write_payload(path):
        payload = (bytes(range(251)) * ((CHUNK * 4) // 251 + 1))[:CHUNK * 3 + 137]
        path.write_bytes(payload)
        return payload

    def run_in_thread(self, job, operation):
        errors = []

        def run():
            try:
                operation()
            except BaseException as error:
                errors.append(error)
            else:
                job.finish(Job.COMPLETED)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, errors

    def wait_for_partial(self, path, total):
        deadline = time.time() + 10
        while time.time() < deadline:
            if path.exists() and 0 < path.stat().st_size < total:
                return path.stat().st_size
            time.sleep(0.02)
        self.fail(f"Expected a non-empty partial file at {path}")

    def test_upload_pause_resumes_from_remote_partial_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "large.bin"
            payload = self.write_payload(source)
            client, server = self.make_client_server(root)
            job = PauseAfterChunkJob("Send", source.name)
            self.assertTrue(job.start())
            thread, errors = self.run_in_thread(job, lambda: run_send(job, client, [str(source)]))

            self.assertTrue(job.pause_reached.wait(10))
            partial = Path(server.cfg.recv_dir) / "Source PC" / (source.name + ".part")
            partial_size = self.wait_for_partial(partial, len(payload))
            paused_progress = job.done
            time.sleep(0.1)
            self.assertEqual(job.state, Job.PAUSED)
            self.assertEqual(job.done, paused_progress)
            self.assertGreater(partial_size, 0)
            self.assertTrue(job.resume())
            thread.join(15)

            self.assertFalse(thread.is_alive(), "Upload did not finish after resume")
            self.assertEqual(errors, [])
            self.assertEqual(job.state, Job.COMPLETED)
            received = Path(server.cfg.recv_dir) / "Source PC" / source.name
            self.assertEqual(received.read_bytes(), payload)

    def test_download_pause_resumes_from_local_partial_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            shared = root / "shared"
            shared.mkdir()
            source = shared / "large.bin"
            payload = self.write_payload(source)
            client, _ = self.make_client_server(root, shared)
            destination = root / "downloads"
            job = PauseAfterChunkJob("Get", source.name)
            self.assertTrue(job.start())
            items = [(source.name, f"{shared.name}/{source.name}", False, len(payload))]
            thread, errors = self.run_in_thread(
                job, lambda: run_get(job, client, items, str(destination)))

            self.assertTrue(job.pause_reached.wait(10))
            partial = destination / (source.name + ".part")
            partial_size = self.wait_for_partial(partial, len(payload))
            paused_progress = job.done
            time.sleep(0.1)
            self.assertEqual(job.state, Job.PAUSED)
            self.assertEqual(job.done, paused_progress)
            self.assertGreater(partial_size, 0)
            self.assertTrue(job.resume())
            thread.join(15)

            self.assertFalse(thread.is_alive(), "Download did not finish after resume")
            self.assertEqual(errors, [])
            self.assertEqual(job.state, Job.COMPLETED)
            self.assertEqual((destination / source.name).read_bytes(), payload)

    def test_repeated_pause_resume_and_terminal_action_guards(self):
        job = Job("Send", "sample")
        self.assertTrue(job.pause())
        self.assertFalse(job.pause())
        self.assertTrue(job.resume())
        self.assertTrue(job.start())
        self.assertTrue(job.pause())
        self.assertTrue(job.resume())
        job.finish(Job.COMPLETED)
        self.assertFalse(job.pause())
        self.assertFalse(job.resume())

    def test_cancel_while_paused_wakes_transfer_and_blocks_resume(self):
        job = Job("Send", "sample")
        self.assertTrue(job.start())
        self.assertTrue(job.pause())
        errors = []

        def wait():
            try:
                job.wait_until_resumed()
            except Exception as error:
                errors.append(error)

        worker = threading.Thread(target=wait, daemon=True)
        worker.start()
        self.assertTrue(job.request_cancel())
        worker.join(2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], Cancelled)
        self.assertEqual(job.state, Job.CANCELLING)
        job.finish(Job.CANCELLED)
        self.assertFalse(job.resume())

    def test_failed_job_cannot_be_paused_or_resumed(self):
        job = Job("Get", "failed")
        job.finish(Job.FAILED, "remote unavailable")

        self.assertFalse(job.pause())
        self.assertFalse(job.resume())

    def test_paused_retry_waits_for_resume_without_consuming_retry_attempts(self):
        job = Job("Send", "sample")
        self.assertTrue(job.start())
        self.assertTrue(job.pause())
        calls = []

        def operation():
            calls.append("called")
            job.checkpoint()

        worker = threading.Thread(target=with_retry, args=(job, operation), daemon=True)
        worker.start()
        time.sleep(0.1)
        self.assertTrue(worker.is_alive())
        self.assertEqual(len(calls), 1)
        self.assertTrue(job.resume())
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(calls), 2)


class TransferQueueTests(unittest.TestCase):
    def make_queue(self, jobs):
        app = object.__new__(App)
        app.jobs = jobs
        app.queue_condition = threading.Condition()
        app.queue_stopping = False
        app.ui_q = queue.Queue()
        for job in jobs:
            job.refresh_pane = SimpleNamespace(path="", go=lambda *args, **kwargs: None)
        return app

    @staticmethod
    def stop_worker(app, worker):
        with app.queue_condition:
            app.queue_stopping = True
            app.queue_condition.notify_all()
        worker.join(2)
        if worker.is_alive():
            raise AssertionError("Queue worker did not stop")

    def test_queue_runs_transfers_sequentially_in_insertion_order(self):
        first, second = Job("Send", "first"), Job("Get", "second")
        order = []
        second_started = threading.Event()
        first_release = threading.Event()

        def first_work():
            order.append("first")
            first_release.wait(3)

        def second_work():
            order.append("second")
            second_started.set()

        first.work, second.work = first_work, second_work
        app = self.make_queue([first, second])
        worker = threading.Thread(target=App.queue_loop, args=(app,), daemon=True)
        worker.start()
        deadline = time.time() + 2
        while first.state != Job.TRANSFERRING and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(first.state, Job.TRANSFERRING)
        self.assertEqual(second.state, Job.QUEUED)
        first_release.set()
        self.assertTrue(second_started.wait(2))
        deadline = time.time() + 2
        while second.state != Job.COMPLETED and time.time() < deadline:
            time.sleep(0.01)
        self.stop_worker(app, worker)

        self.assertEqual(order, ["first", "second"])
        self.assertEqual(first.state, Job.COMPLETED)
        self.assertEqual(second.state, Job.COMPLETED)

    def test_paused_queued_job_is_skipped_until_resumed(self):
        paused, next_job = Job("Send", "paused"), Job("Get", "next")
        self.assertTrue(paused.pause())
        order = []
        next_job.work = lambda: order.append("next")
        paused.work = lambda: order.append("paused")
        app = self.make_queue([paused, next_job])
        worker = threading.Thread(target=App.queue_loop, args=(app,), daemon=True)
        worker.start()
        deadline = time.time() + 2
        while next_job.state != Job.COMPLETED and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(order, ["next"])
        with app.queue_condition:
            self.assertTrue(paused.resume())
            app.queue_condition.notify_all()
        deadline = time.time() + 2
        while paused.state != Job.COMPLETED and time.time() < deadline:
            time.sleep(0.01)
        self.stop_worker(app, worker)

        self.assertEqual(order, ["next", "paused"])
        self.assertEqual(paused.state, Job.COMPLETED)

    def test_pausing_active_job_keeps_queue_sequential_until_resume(self):
        active, queued = Job("Send", "active"), Job("Get", "queued")
        active_started = threading.Event()
        queued_started = threading.Event()
        order = []

        def active_work():
            active_started.set()
            deadline = time.time() + 2
            while active.state != Job.PAUSED and time.time() < deadline:
                time.sleep(0.01)
            active.wait_until_resumed()
            order.append("active")

        def queued_work():
            queued_started.set()
            order.append("queued")

        active.work, queued.work = active_work, queued_work
        app = self.make_queue([active, queued])
        worker = threading.Thread(target=App.queue_loop, args=(app,), daemon=True)
        worker.start()
        self.assertTrue(active_started.wait(2))
        self.assertTrue(active.pause())
        time.sleep(0.1)
        self.assertFalse(queued_started.is_set())
        self.assertEqual(queued.state, Job.QUEUED)
        self.assertTrue(active.resume())
        self.assertTrue(queued_started.wait(2))
        deadline = time.time() + 2
        while queued.state != Job.COMPLETED and time.time() < deadline:
            time.sleep(0.01)
        self.stop_worker(app, worker)

        self.assertEqual(order, ["active", "queued"])
        self.assertEqual(active.state, Job.COMPLETED)
        self.assertEqual(queued.state, Job.COMPLETED)

    def test_cancelled_queued_job_is_not_started(self):
        job = Job("Send", "cancelled")
        self.assertTrue(job.request_cancel())
        order = []
        job.work = lambda: order.append("started")
        app = self.make_queue([job])
        worker = threading.Thread(target=App.queue_loop, args=(app,), daemon=True)
        worker.start()
        time.sleep(0.1)
        self.stop_worker(app, worker)

        self.assertEqual(order, [])
        self.assertEqual(job.state, Job.CANCELLED)
        self.assertTrue(job.finished)

    def test_queue_controls_follow_selected_job_state(self):
        app = object.__new__(App)
        job = Job("Send", "selected")
        app.selected_jobs = lambda: [job]
        app.pause_btn = SimpleNamespace(configure=Mock())
        app.resume_btn = SimpleNamespace(configure=Mock())
        app.cancel_btn = SimpleNamespace(configure=Mock())
        App.update_queue_controls(app)
        self.assertEqual(app.pause_btn.configure.call_args.kwargs["state"], "normal")
        self.assertEqual(app.resume_btn.configure.call_args.kwargs["state"], "disabled")
        self.assertEqual(app.cancel_btn.configure.call_args.kwargs["state"], "normal")

        job.pause()
        App.update_queue_controls(app)
        self.assertEqual(app.pause_btn.configure.call_args.kwargs["state"], "disabled")
        self.assertEqual(app.resume_btn.configure.call_args.kwargs["state"], "normal")

        job.finish(Job.FAILED, "remote unavailable")
        App.update_queue_controls(app)
        self.assertEqual(app.pause_btn.configure.call_args.kwargs["state"], "disabled")
        self.assertEqual(app.resume_btn.configure.call_args.kwargs["state"], "disabled")
        self.assertEqual(app.cancel_btn.configure.call_args.kwargs["state"], "disabled")

    def test_queue_row_reports_paused_status_and_byte_progress(self):
        app = object.__new__(App)
        job = Job("Get", "sample.bin")
        self.assertTrue(job.start())
        job.total = 10
        job.report_progress(4)
        self.assertTrue(job.pause())
        app.job_rows = {job: "row-1"}
        app.tx = SimpleNamespace(item=Mock())
        app.update_queue_controls = Mock()

        App.update_jobs(app)

        values = app.tx.item.call_args.kwargs["values"]
        self.assertEqual(values[2], "40% · 4 B / 10 B")
        self.assertEqual(values[4], "Paused")

    def test_failed_transfer_is_marked_and_next_job_runs(self):
        failed, following = Job("Send", "failed"), Job("Get", "following")
        following_ran = threading.Event()

        def fail():
            raise RuntimeError("expected test failure")

        failed.work = fail
        following.work = following_ran.set
        app = self.make_queue([failed, following])
        worker = threading.Thread(target=App.queue_loop, args=(app,), daemon=True)
        with patch("easylan_app.gui.log"):
            worker.start()
            self.assertTrue(following_ran.wait(2))
            deadline = time.time() + 2
            while following.state != Job.COMPLETED and time.time() < deadline:
                time.sleep(0.01)
            self.stop_worker(app, worker)

        self.assertEqual(failed.state, Job.FAILED)
        self.assertEqual(failed.error, "expected test failure")
        self.assertEqual(following.state, Job.COMPLETED)


if __name__ == "__main__":
    unittest.main()
