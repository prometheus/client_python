import gzip
from unittest import TestCase
from wsgiref.util import setup_testing_defaults

from prometheus_client import CollectorRegistry, Counter, make_wsgi_app
from prometheus_client.exposition import _bake_output, CONTENT_TYPE_PLAIN_0_0_4


class WSGITest(TestCase):
    def setUp(self):
        self.registry = CollectorRegistry()
        self.captured_status = None
        self.captured_headers = None
        # Setup WSGI environment
        self.environ = {}
        setup_testing_defaults(self.environ)

    def capture(self, status, header):
        self.captured_status = status
        self.captured_headers = header

    def increment_metrics(self, metric_name, help_text, increments):
        c = Counter(metric_name, help_text, registry=self.registry)
        for _ in range(increments):
            c.inc()

    def assert_outputs(self, outputs, metric_name, help_text, increments, compressed):
        self.assertEqual(len(outputs), 1)
        if compressed:
            output = gzip.decompress(outputs[0]).decode(encoding="utf-8")
        else:
            output = outputs[0].decode('utf8')
        # Status code
        self.assertEqual(self.captured_status, "200 OK")
        # Headers
        num_of_headers = 2 if compressed else 1
        self.assertEqual(len(self.captured_headers), num_of_headers)
        self.assertIn(("Content-Type", CONTENT_TYPE_PLAIN_0_0_4), self.captured_headers)
        if compressed:
            self.assertIn(("Content-Encoding", "gzip"), self.captured_headers)
        # Body
        self.assertIn("# HELP " + metric_name + "_total " + help_text + "\n", output)
        self.assertIn("# TYPE " + metric_name + "_total counter\n", output)
        self.assertIn(metric_name + "_total " + str(increments) + ".0\n", output)

    def validate_metrics(self, metric_name, help_text, increments):
        """
        WSGI app serves the metrics from the provided registry.
        """
        self.increment_metrics(metric_name, help_text, increments)
        # Create and run WSGI app
        app = make_wsgi_app(self.registry)
        outputs = app(self.environ, self.capture)
        # Assert outputs
        self.assert_outputs(outputs, metric_name, help_text, increments, compressed=False)

    def test_report_metrics_1(self):
        self.validate_metrics("counter", "A counter", 2)

    def test_name_filter_on_restricted_registry(self):
        for name in ('allowed', 'unrequested', 'excluded'):
            self.increment_metrics(name, name, 1)
        restricted = self.registry.restricted_registry(['allowed_total', 'unrequested_total'])
        self.environ['QUERY_STRING'] = 'name[]=allowed_total&name[]=excluded_total'

        output = make_wsgi_app(restricted)(self.environ, self.capture)

        self.assertEqual(self.captured_status, '200 OK')
        self.assertIn(b'allowed_total 1.0', output[0])
        self.assertNotIn(b'unrequested_total', output[0])
        self.assertNotIn(b'excluded_total', output[0])

    def test_filtered_openmetrics_preserves_unit(self):
        counter = Counter('response_size', 'Response size', unit='bytes', registry=self.registry)
        counter.inc(7)
        self.environ['HTTP_ACCEPT'] = 'application/openmetrics-text; version=1.0.0'
        self.environ['QUERY_STRING'] = 'name[]=response_size_bytes_total'

        output = make_wsgi_app(self.registry)(self.environ, self.capture)

        self.assertEqual(self.captured_status, '200 OK')
        self.assertEqual(
            output,
            [
                b'# HELP response_size_bytes Response size\n'
                b'# TYPE response_size_bytes counter\n'
                b'# UNIT response_size_bytes bytes\n'
                b'response_size_bytes_total 7.0\n'
                b'# EOF\n'
            ],
        )

    def test_report_metrics_2(self):
        self.validate_metrics("counter", "Another counter", 3)

    def test_report_metrics_3(self):
        self.validate_metrics("requests", "Number of requests", 5)

    def test_report_metrics_4(self):
        self.validate_metrics("failed_requests", "Number of failed requests", 7)

    def test_favicon_path(self):
        from unittest.mock import patch

        # Create mock to enable counting access of _bake_output
        with patch("prometheus_client.exposition._bake_output", side_effect=_bake_output) as mock:
            # Create and run WSGI app
            app = make_wsgi_app(self.registry)
            # Try accessing the favicon path
            favicon_environ = dict(self.environ)
            favicon_environ['PATH_INFO'] = '/favicon.ico'
            outputs = app(favicon_environ, self.capture)
            # Test empty response
            self.assertEqual(outputs, [b''])
            self.assertEqual(mock.call_count, 0)
            # Try accessing normal paths
            app(self.environ, self.capture)
            self.assertEqual(mock.call_count, 1)

    def test_gzip(self):
        # Increment a metric
        metric_name = "counter"
        help_text = "A counter"
        increments = 2
        self.increment_metrics(metric_name, help_text, increments)
        app = make_wsgi_app(self.registry)
        # Try accessing metrics using the gzip Accept-Content header.
        gzip_environ = dict(self.environ)
        gzip_environ['HTTP_ACCEPT_ENCODING'] = 'gzip'
        outputs = app(gzip_environ, self.capture)
        # Assert outputs are compressed.
        self.assert_outputs(outputs, metric_name, help_text, increments, compressed=True)

    def test_gzip_disabled(self):
        # Increment a metric
        metric_name = "counter"
        help_text = "A counter"
        increments = 2
        self.increment_metrics(metric_name, help_text, increments)
        # Disable compression explicitly.
        app = make_wsgi_app(self.registry, disable_compression=True)
        # Try accessing metrics using the gzip Accept-Content header.
        gzip_environ = dict(self.environ)
        gzip_environ['HTTP_ACCEPT_ENCODING'] = 'gzip'
        outputs = app(gzip_environ, self.capture)
        # Assert outputs are not compressed.
        self.assert_outputs(outputs, metric_name, help_text, increments, compressed=False)

    def test_gzip_quality(self):
        self.increment_metrics("counter", "A counter", 2)
        app = make_wsgi_app(self.registry)
        for encoding, compressed in [
            ("gzip;q=0", False),
            ("gzip;q=0.0", False),
            ("br, GZip; Q=0", False),
            ("gzip;q=0.5", True),
            ("gzip;q=bogus", False),
        ]:
            with self.subTest(encoding=encoding):
                environ = dict(self.environ)
                environ['HTTP_ACCEPT_ENCODING'] = encoding
                outputs = app(environ, self.capture)
                self.assert_outputs(outputs, "counter", "A counter", 2, compressed)
