import os
import tempfile
import unittest

from prometheus_client import CollectorRegistry, ProcessCollector


class TestProcessCollector(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.test_proc = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'proc')

    def test_working(self):
        collector = ProcessCollector(proc=self.test_proc, pid=lambda: 26231, registry=self.registry)
        collector._ticks = 100
        collector._pagesize = 4096

        self.assertEqual(17.21, self.registry.get_sample_value('process_cpu_seconds_total'))
        self.assertEqual(56274944.0, self.registry.get_sample_value('process_virtual_memory_bytes'))
        self.assertEqual(8114176, self.registry.get_sample_value('process_resident_memory_bytes'))
        self.assertEqual(1418184099.75, self.registry.get_sample_value('process_start_time_seconds'))
        self.assertEqual(2048.0, self.registry.get_sample_value('process_max_fds'))
        self.assertEqual(5.0, self.registry.get_sample_value('process_open_fds'))
        self.assertEqual(None, self.registry.get_sample_value('process_fake_namespace'))

    def test_namespace(self):
        collector = ProcessCollector(proc=self.test_proc, pid=lambda: 26231, registry=self.registry, namespace='n')
        collector._ticks = 100
        collector._pagesize = 4096

        self.assertEqual(17.21, self.registry.get_sample_value('n_process_cpu_seconds_total'))
        self.assertEqual(56274944.0, self.registry.get_sample_value('n_process_virtual_memory_bytes'))
        self.assertEqual(8114176, self.registry.get_sample_value('n_process_resident_memory_bytes'))
        self.assertEqual(1418184099.75, self.registry.get_sample_value('n_process_start_time_seconds'))
        self.assertEqual(2048.0, self.registry.get_sample_value('n_process_max_fds'))
        self.assertEqual(5.0, self.registry.get_sample_value('n_process_open_fds'))
        self.assertEqual(None, self.registry.get_sample_value('process_cpu_seconds_total'))

    def test_working_584(self):
        collector = ProcessCollector(proc=self.test_proc, pid=lambda: "584\n", registry=self.registry)
        collector._ticks = 100
        collector._pagesize = 4096

        self.assertEqual(0.0, self.registry.get_sample_value('process_cpu_seconds_total'))
        self.assertEqual(10395648.0, self.registry.get_sample_value('process_virtual_memory_bytes'))
        self.assertEqual(634880, self.registry.get_sample_value('process_resident_memory_bytes'))
        self.assertEqual(1418291667.75, self.registry.get_sample_value('process_start_time_seconds'))
        self.assertEqual(None, self.registry.get_sample_value('process_max_fds'))
        self.assertEqual(None, self.registry.get_sample_value('process_open_fds'))

    def test_limits_without_max_open_files(self):
        # A readable limits file is not guaranteed to contain the
        # "Max open files" line, see
        # https://github.com/home-assistant/core/issues/140045.  The collector
        # used to raise UnboundLocalError (and with it break the import of
        # prometheus_client), instead of just omitting process_max_fds.
        with tempfile.TemporaryDirectory() as tmpdir:
            proc = os.path.join(tmpdir, 'proc')
            os.makedirs(os.path.join(proc, '123', 'fd'))
            with open(os.path.join(proc, 'stat'), 'wb') as stat:
                stat.write(b'btime 1234567890\n')
            with open(os.path.join(proc, '123', 'limits'), 'wb') as limits:
                limits.write(b'Limit                     Soft Limit           Hard Limit           Units\n'
                             b'Max cpu time              unlimited            unlimited            seconds\n'
                             b'Max open fides            2048                 4096                 files\n')
            registry = CollectorRegistry(auto_describe=True)
            ProcessCollector(proc=proc, pid=lambda: 123, registry=registry)

            self.assertEqual(0.0, registry.get_sample_value('process_open_fds'))
            self.assertEqual(None, registry.get_sample_value('process_max_fds'))

    def test_open_fds_without_limits(self):
        with tempfile.TemporaryDirectory() as proc:
            fd = os.path.join(proc, '123', 'fd')
            os.makedirs(fd)
            with open(os.path.join(proc, 'stat'), 'wb') as stat:
                stat.write(b'btime 1234567890\n')
            with open(os.path.join(fd, '0'), 'wb'):
                pass
            ProcessCollector(proc=proc, pid=lambda: 123, registry=self.registry)

            self.assertEqual(1.0, self.registry.get_sample_value('process_open_fds'))
            self.assertIsNone(self.registry.get_sample_value('process_max_fds'))

    def test_max_fds_without_fd_directory(self):
        with tempfile.TemporaryDirectory() as proc:
            os.mkdir(os.path.join(proc, '123'))
            with open(os.path.join(proc, 'stat'), 'wb') as stat:
                stat.write(b'btime 1234567890\n')
            with open(os.path.join(proc, '123', 'limits'), 'wb') as limits:
                limits.write(b'Max open files            2048                 4096                 files\n')
            ProcessCollector(proc=proc, pid=lambda: 123, registry=self.registry)

            self.assertEqual(2048.0, self.registry.get_sample_value('process_max_fds'))
            self.assertIsNone(self.registry.get_sample_value('process_open_fds'))

    def test_unlimited_max_fds(self):
        # The soft limit in /proc/<pid>/limits is the word "unlimited"
        # (e.g. under systemd LimitNOFILE=infinity), not a number. The
        # collector used to crash collect() with a ValueError from
        # float(b'unlimited'), failing the whole scrape. An unlimited
        # limit is reported as +Inf.
        with tempfile.TemporaryDirectory() as proc:
            os.makedirs(os.path.join(proc, '123', 'fd'))
            with open(os.path.join(proc, 'stat'), 'wb') as stat:
                stat.write(b'btime 1234567890\n')
            with open(os.path.join(proc, '123', 'limits'), 'wb') as limits:
                limits.write(b'Limit                     Soft Limit           Hard Limit           Units\n'
                             b'Max open files            unlimited            unlimited            files\n')
            ProcessCollector(proc=proc, pid=lambda: 123, registry=self.registry)

            self.assertEqual(float('inf'), self.registry.get_sample_value('process_max_fds'))
            self.assertEqual(0.0, self.registry.get_sample_value('process_open_fds'))

    def test_malformed_limits_value(self):
        # A non-numeric soft limit that is not "unlimited" must omit
        # process_max_fds instead of raising out of collect().
        with tempfile.TemporaryDirectory() as proc:
            os.makedirs(os.path.join(proc, '123', 'fd'))
            with open(os.path.join(proc, 'stat'), 'wb') as stat:
                stat.write(b'btime 1234567890\n')
            with open(os.path.join(proc, '123', 'limits'), 'wb') as limits:
                limits.write(b'Max open files            banana               4096                 files\n')
            ProcessCollector(proc=proc, pid=lambda: 123, registry=self.registry)

            self.assertIsNone(self.registry.get_sample_value('process_max_fds'))
            self.assertEqual(0.0, self.registry.get_sample_value('process_open_fds'))

    def test_truncated_stat(self):
        # A process exiting mid-read can leave a truncated stat file.
        # The stat-derived metrics are omitted, but collect() must not
        # raise and the remaining metrics are still reported.
        with tempfile.TemporaryDirectory() as proc:
            os.makedirs(os.path.join(proc, '123', 'fd'))
            with open(os.path.join(proc, 'stat'), 'wb') as stat:
                stat.write(b'btime 1234567890\n')
            with open(os.path.join(proc, '123', 'stat'), 'wb') as stat:
                stat.write(b'123 (python) S')
            with open(os.path.join(proc, '123', 'limits'), 'wb') as limits:
                limits.write(b'Max open files            2048                 4096                 files\n')
            ProcessCollector(proc=proc, pid=lambda: 123, registry=self.registry)

            self.assertIsNone(self.registry.get_sample_value('process_cpu_seconds_total'))
            self.assertEqual(2048.0, self.registry.get_sample_value('process_max_fds'))
            self.assertEqual(0.0, self.registry.get_sample_value('process_open_fds'))

    def test_working_fake_pid(self):
        collector = ProcessCollector(proc=self.test_proc, pid=lambda: 123, registry=self.registry)
        collector._ticks = 100
        collector._pagesize = 4096

        self.assertEqual(None, self.registry.get_sample_value('process_cpu_seconds_total'))
        self.assertEqual(None, self.registry.get_sample_value('process_virtual_memory_bytes'))
        self.assertEqual(None, self.registry.get_sample_value('process_resident_memory_bytes'))
        self.assertEqual(None, self.registry.get_sample_value('process_start_time_seconds'))
        self.assertEqual(None, self.registry.get_sample_value('process_max_fds'))
        self.assertEqual(None, self.registry.get_sample_value('process_open_fds'))
        self.assertEqual(None, self.registry.get_sample_value('process_fake_namespace'))


if __name__ == '__main__':
    unittest.main()
