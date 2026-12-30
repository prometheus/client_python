import socketserver as SocketServer
import threading
import unittest
from unittest.mock import MagicMock, patch

from prometheus_client import CollectorRegistry, Gauge
from prometheus_client.bridge.graphite import _RegularPush, GraphiteBridge


def fake_timer():
    return 1434898897.5


class TestGraphiteBridge(unittest.TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()

        self.data = ''

        class TCPHandler(SocketServer.BaseRequestHandler):
            def handle(s):
                self.data = s.request.recv(1024)

        server = SocketServer.TCPServer(('', 0), TCPHandler)

        class ServingThread(threading.Thread):
            def run(self):
                server.handle_request()
                server.socket.close()

        self.t = ServingThread()
        self.t.start()

        # Explicitly use localhost as the target host, since connecting to 0.0.0.0 fails on Windows
        self.address = ('localhost', server.server_address[1])
        self.gb = GraphiteBridge(self.address, self.registry, _timer=fake_timer)

    def _use_tags(self):
        self.gb = GraphiteBridge(self.address, self.registry, tags=True, _timer=fake_timer)

    def test_nolabels(self):
        gauge = Gauge('g', 'help', registry=self.registry)
        gauge.inc()

        self.gb.push()
        self.t.join()

        self.assertEqual(b'g 1.0 1434898897\n', self.data)

    def test_labels(self):
        labels = Gauge('labels', 'help', ['a', 'b'], registry=self.registry)
        labels.labels('c', 'd').inc()

        self.gb.push()
        self.t.join()

        self.assertEqual(b'labels.a.c.b.d 1.0 1434898897\n', self.data)

    def test_labels_tags(self):
        self._use_tags()
        labels = Gauge('labels', 'help', ['a', 'b'], registry=self.registry)
        labels.labels('c', 'd').inc()

        self.gb.push()
        self.t.join()

        self.assertEqual(b'labels;a=c;b=d 1.0 1434898897\n', self.data)

    def test_empty_label_values_tags(self):
        self._use_tags()
        labels = Gauge('labels', 'help', ['a', 'b'], registry=self.registry)
        labels.labels('', 'd').inc()
        labels.labels('', '').inc()

        self.gb.push()
        self.t.join()

        self.assertEqual(b'labels;b=d 1.0 1434898897\nlabels 1.0 1434898897\n', self.data)

    def test_prefix(self):
        labels = Gauge('labels', 'help', ['a', 'b'], registry=self.registry)
        labels.labels('c', 'd').inc()

        self.gb.push(prefix='pre.fix')
        self.t.join()

        self.assertEqual(b'pre.fix.labels.a.c.b.d 1.0 1434898897\n', self.data)

    def test_prefix_tags(self):
        self._use_tags()
        labels = Gauge('labels', 'help', ['a', 'b'], registry=self.registry)
        labels.labels('c', 'd').inc()

        self.gb.push(prefix='pre.fix')
        self.t.join()

        self.assertEqual(b'pre.fix.labels;a=c;b=d 1.0 1434898897\n', self.data)

    def test_sanitizing(self):
        labels = Gauge('labels', 'help', ['a'], registry=self.registry)
        labels.labels('c.:8').inc()

        self.gb.push()
        self.t.join()

        self.assertEqual(b'labels.a.c__8 1.0 1434898897\n', self.data)

    def test_sanitizing_tags(self):
        self._use_tags()
        labels = Gauge('labels', 'help', ['a'], registry=self.registry)
        labels.labels('c.:8').inc()

        self.gb.push()
        self.t.join()

        self.assertEqual(b'labels;a=c__8 1.0 1434898897\n', self.data)


class TestRegularPush(unittest.TestCase):
    def test_keeps_pushing_after_an_error(self):
        pushed = threading.Event()
        prefixes = []

        class Pusher:
            def push(self, prefix=''):
                prefixes.append(prefix)
                if len(prefixes) == 1:
                    raise ValueError('collector failed')
                pushed.set()
                # Park the daemon thread so it stops pushing.
                threading.Event().wait()

        t = _RegularPush(Pusher(), 0.01, 'pre')
        t.daemon = True
        with self.assertLogs(level='ERROR') as logs:
            t.start()
            self.assertTrue(pushed.wait(5))

        self.assertEqual(['pre', 'pre'], prefixes)
        self.assertIn('ValueError: collector failed', logs.output[0])


class TestGraphiteBridgeSocketCleanup(unittest.TestCase):
    def test_closes_socket_when_sendall_fails(self):
        registry = CollectorRegistry()
        Gauge('g', 'help', registry=registry).inc()
        bridge = GraphiteBridge(('127.0.0.1', 2003), registry=registry, _timer=fake_timer)

        sock = MagicMock()
        sock.sendall.side_effect = BrokenPipeError('connection reset by peer')
        sock.__enter__.return_value = sock
        sock.__exit__.side_effect = lambda exc_type, exc, tb: (sock.close(), False)[1]

        with patch('prometheus_client.bridge.graphite.socket.create_connection', return_value=sock):
            with self.assertRaises(BrokenPipeError):
                bridge.push()

        sock.__exit__.assert_called_once()
        sock.close.assert_called_once()
