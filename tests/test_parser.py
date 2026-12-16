import importlib.util
import math
import unittest

from prometheus_client.core import (
    CollectorRegistry, CounterMetricFamily, GaugeMetricFamily,
    HistogramMetricFamily, Metric, Sample, SummaryMetricFamily,
)
from prometheus_client.exposition import generate_latest
from prometheus_client.openmetrics.exposition import ALLOWUTF8
from prometheus_client.parser import text_string_to_metric_families


class TestParse(unittest.TestCase):
    def assertEqualMetrics(self, first, second, msg=None):
        super().assertEqual(first, second, msg)

        # Test that samples are actually named tuples of type Sample.
        for a, b in zip(first, second):
            for sa, sb in zip(a.samples, b.samples):
                assert sa.name == sb.name

    def test_string_parser_uses_file_parser(self):
        from io import StringIO
        from unittest.mock import patch

        from prometheus_client import parser

        for text in ('m 1', 'm 1\n'):
            with self.subTest(text=text):
                original = parser.text_fd_to_metric_families
                with patch.object(parser, 'text_fd_to_metric_families', wraps=original) as reader:
                    result = parser.text_string_to_metric_families(text)
                    reader.assert_not_called()
                    self.assertEqual([family.name for family in result], ['m'])
                    (fd,), _ = reader.call_args
                    self.assertIsInstance(fd, StringIO)
                    self.assertEqual(fd.getvalue(), text)

    def test_numeric_error_preserves_parser_frames(self):
        from traceback import walk_tb

        expected = ['text_string_to_metric_families', 'text_fd_to_metric_families',
                    '_parse_sample', '_parse_value_and_timestamp', '_parse_value']
        for text in ('m 1e+', 'm 1e+\n'):
            with self.subTest(text=text):
                try:
                    list(text_string_to_metric_families(text))
                except ValueError as error:
                    frames = [frame.f_code.co_name for frame, _ in walk_tb(error.__traceback__)
                              if frame.f_globals.get('__name__') == 'prometheus_client.parser']
                    self.assertEqual(frames, expected)
                    self.assertIsInstance(error.__context__, ValueError)
                else:
                    self.fail('Expected an invalid exponent to raise ValueError')

    def test_label_with_quoted_comma_after_plain_pair(self):
        from prometheus_client.parser import parse_labels

        for openmetrics in (False, True):
            labels = parse_labels('a="1","a,b"="x,y",c="v"', openmetrics)
            self.assertEqual(list(labels.items()), [('a', '1'), ('a,b', 'x,y'), ('c', 'v')])

    def test_trailing_comma_label_lists(self):
        from prometheus_client.parser import parse_labels

        for text, expected in (
            ('a="1",', {'a': '1'}),
            ('a="1" , ', {'a': '1'}),
            ('a="1",,', None),
            ('a="1", ,', {'a': '1'}),
            (',', {}),
            (',a="1",', {'a': '1'}),
            ('a="x,y",', {'a': 'x,y'}),
            ('a="1"\v,', {'a': '1'}),
            ('a="1"\u2003,', {'a': '1'}),
        ):
            with self.subTest(text=text):
                if expected is None:
                    with self.assertRaises(ValueError) as error:
                        parse_labels(text, False)
                    self.assertEqual(error.exception.args, ('Invalid labels: ' + text,))
                else:
                    self.assertEqual(parse_labels(text, False), expected)
                with self.assertRaises(ValueError) as error:
                    parse_labels(text, True)
                prefix = 'leading comma: ' if text.startswith(',') else 'Invalid labels: '
                self.assertEqual(error.exception.args, (prefix + text,))

    def test_implicit_metric_name_with_trailing_comma(self):
        from prometheus_client.openmetrics import parser as om

        text = '{"m",} 1\n'
        metric, = text_string_to_metric_families(text)
        self.assertEqual(metric.name, 'm')
        self.assertEqual(metric.samples[0].labels, {})
        self.assertEqual(metric.samples[0].value, 1)
        with self.assertRaises(ValueError) as error:
            list(om.text_string_to_metric_families(text + '# EOF\n'))
        self.assertEqual(error.exception.args, ('Invalid labels: "m",',))

    def test_sample_passes_label_mode_as_second_argument(self):
        from unittest.mock import patch

        from prometheus_client import parser

        original = parser.parse_labels

        def read_labels(text, openmetrics):
            self.assertIs(openmetrics, False)
            return original(text, openmetrics)

        with patch.object(parser, 'parse_labels', side_effect=read_labels) as reader:
            families = list(parser.text_string_to_metric_families('m{x="v"} 2'))
            self.assertEqual(families[0].samples[0].labels, {'x': 'v'})
            reader.assert_called_once_with('x="v"', False)

    def test_simple_counter(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a help
a 1
""")
        self.assertEqualMetrics([CounterMetricFamily("a", "help", value=1)], list(families))

    def test_utf8_counter(self):
        families = text_string_to_metric_families("""# TYPE "a.b" counter
# HELP "a.b" help
{"a.b"} 1
""")
        self.assertEqualMetrics([CounterMetricFamily("a.b", "help", value=1)], list(families))

    def test_complex_name_counter(self):
        families = text_string_to_metric_families("""# TYPE "my.counter{} # = \\" \\n" counter
# HELP "my.counter{} # = \\" \\n" help
{"my.counter{} # = \\" \\n", "awful. }}{{ # HELP EOF name"="\\n yikes } \\" value"} 1
""")
        metric = CounterMetricFamily("my.counter{} # = \" \n", "help", labels={'awful. }}{{ # HELP EOF name': '\n yikes } " value'})
        metric.add_sample("my.counter{} # = \" \n_total", {'awful. }}{{ # HELP EOF name': '\n yikes } " value'}, 1)
        self.assertEqual([metric], list(families))

    def test_simple_gauge(self):
        families = text_string_to_metric_families("""# TYPE a gauge
# HELP a help
a 1
""")
        self.assertEqualMetrics([GaugeMetricFamily("a", "help", value=1)], list(families))

    def test_simple_summary(self):
        families = text_string_to_metric_families("""# TYPE a summary
# HELP a help
a_count 1
a_sum 2
""")
        summary = SummaryMetricFamily("a", "help", count_value=1, sum_value=2)
        self.assertEqualMetrics([summary], list(families))

    def test_summary_quantiles(self):
        families = text_string_to_metric_families("""# TYPE a summary
# HELP a help
a_count 1
a_sum 2
a{quantile="0.5"} 0.7
""")
        # The Python client doesn't support quantiles, but we
        # still need to be able to parse them.
        metric_family = SummaryMetricFamily("a", "help", count_value=1, sum_value=2)
        metric_family.add_sample("a", {"quantile": "0.5"}, 0.7)
        self.assertEqualMetrics([metric_family], list(families))

    def test_simple_histogram(self):
        families = text_string_to_metric_families("""# TYPE a histogram
# HELP a help
a_bucket{le="1"} 0
a_bucket{le="+Inf"} 3
a_count 3
a_sum 2
""")
        self.assertEqualMetrics([HistogramMetricFamily("a", "help", sum_value=2, buckets=[("1", 0.0), ("+Inf", 3.0)])],
                                list(families))

    def test_no_metadata(self):
        families = text_string_to_metric_families("""a 1
""")
        metric_family = Metric("a", "", "untyped")
        metric_family.add_sample("a", {}, 1)
        self.assertEqualMetrics([metric_family], list(families))

    def test_untyped(self):
        # https://github.com/prometheus/client_python/issues/79
        families = text_string_to_metric_families("""# HELP redis_connected_clients Redis connected clients
# TYPE redis_connected_clients untyped
redis_connected_clients{instance="rough-snowflake-web",port="6380"} 10.0
redis_connected_clients{instance="rough-snowflake-web",port="6381"} 12.0
""")
        m = Metric("redis_connected_clients", "Redis connected clients", "untyped")
        m.samples = [
            Sample("redis_connected_clients", {"instance": "rough-snowflake-web", "port": "6380"}, 10),
            Sample("redis_connected_clients", {"instance": "rough-snowflake-web", "port": "6381"}, 12),
        ]
        self.assertEqualMetrics([m], list(families))

    def test_type_help_switched(self):
        families = text_string_to_metric_families("""# HELP a help
# TYPE a counter
a 1
""")
        self.assertEqualMetrics([CounterMetricFamily("a", "help", value=1)], list(families))

    def test_blank_lines_and_comments(self):
        families = text_string_to_metric_families("""
# TYPE a counter
# FOO a
# BAR b
# HELP a help

a 1
""")
        self.assertEqualMetrics([CounterMetricFamily("a", "help", value=1)], list(families))

    def test_comments_parts_are_not_validated_against_legacy_metric_name(self):
        # https://github.com/prometheus/client_python/issues/1108
        families = text_string_to_metric_families("""
# A simple. comment line where third token cannot be matched against METRIC_NAME_RE under validation.py
# 3565 12345/4436467 another random comment line where third token cannot be matched against METRIC_NAME_RE under validation.py
""")
        self.assertEqualMetrics([], list(families))

    def test_extra_whitespace(self):
        families = text_string_to_metric_families("""# TYPE  a  counter
# HELP  a  help
a  1
""")
        self.assertEqualMetrics([CounterMetricFamily("a", "help", value=1)], list(families))

    def test_metadata_preserves_help_whitespace(self):
        text = "#\vTYPE\ta\fgauge\n# HELP  a\t  first  second\tthird\na 1"
        self.assertEqualMetrics(
            [GaugeMetricFamily("a", "first  second\tthird", value=1)],
            list(text_string_to_metric_families(text)),
        )

    def test_metadata_help_with_literal_quotes_and_tabs(self):
        text = (
            '# TYPE m_q counter\n'
            '# HELP m_q desc  with "literal quotes" and\ttab\n'
            'm_q{k1="v1",k2="v2"} 42\n'
        )
        m = CounterMetricFamily("m_q", 'desc  with "literal quotes" and\ttab', labels=["k1", "k2"])
        m.add_metric(["v1", "v2"], 42)
        self.assertEqualMetrics([m], list(text_string_to_metric_families(text)))

    def test_metadata_only_splits_on_ascii_whitespace(self):
        for separator in ("\u00a0", "\x1c"):
            with self.subTest(separator=separator):
                text = f"# TYPE{separator}a gauge\na 1"
                metric = Metric("a", "", "untyped")
                metric.add_sample("a", {}, 1)
                self.assertEqualMetrics([metric], list(text_string_to_metric_families(text)))

    def test_sample_fast_path_edge_boundaries(self):
        text = (
            '# TYPE edge gauge\n'
            '# HELP edge fast path boundaries\n'
            'edge{a="b{c}d", b="x, y=",} 1.5\n'
            'edge{a="1"} 7\n'
            'edge 0\n'
        )
        fams = list(text_string_to_metric_families(text))
        self.assertEqual(len(fams), 1)
        self.assertEqual(fams[0].samples[0].labels, {"a": "b{c}d", "b": "x, y="})
        self.assertIsInstance(fams[0].samples[0].value, float)
        self.assertEqual(fams[0].samples[0].value, 1.5)
        self.assertIsInstance(fams[0].samples[1].value, int)
        self.assertEqual(fams[0].samples[1].value, 7)
        self.assertEqual(fams[0].samples[2].labels, {})
        self.assertEqual(fams[0].samples[2].value, 0)

        for bad in (
            'edge{__reserved="1"} 1\n',
            'edge{a="1",a="2"} 1\n',
            'edge{a="1",,} 1\n',
            'edge{a="1" b="2"} 1\n',
            'edge{a="1",?b="2"} 1\n',
            'edge{a="1"} 1_000\n',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    list(text_string_to_metric_families(bad))

    def test_utf8_metric_names_with_braces_and_escaped_braces(self):
        # Regression test for UTF-8 metric names containing braces or escaped
        # braces (see PR #1182 review discussion).
        text = (
            '# TYPE "my{metric}" gauge\n'
            '# HELP "my{metric}" braces inside quoted UTF-8 metric name\n'
            '{"my{metric}", label="v{1}"} 3.5\n'
            '# TYPE "m\\{x\\}" counter\n'
            '{"m\\{x\\}", k="v{2}"} 2\n'
        )
        fams = list(text_string_to_metric_families(text))
        self.assertEqual(len(fams), 2)
        self.assertEqual(fams[0].name, "my{metric}")
        self.assertEqual(fams[0].samples[0].labels, {"label": "v{1}"})
        self.assertEqual(fams[0].samples[0].value, 3.5)
        self.assertEqual(fams[1].name, "m\\{x\\}")
        self.assertEqual(fams[1].samples[0].labels, {"k": "v{2}"})
        self.assertEqual(fams[1].samples[0].value, 2)

        # Braces inside the quoted name must not be read as a label set.
        with self.assertRaises(ValueError) as error:
            list(text_string_to_metric_families('"my{metric}" 1\n'))
        self.assertEqual(error.exception.args, ('invalid metric name:"my{metric}" 1',))

    def test_invalid_decimal_preserves_conversion_error_context(self):
        token = "3e+"
        with self.assertRaises(ValueError) as integer:
            int(token)
        with self.assertRaises(ValueError) as sample:
            list(text_string_to_metric_families("m " + token + "\n"))
        self.assertIs(type(sample.exception.__context__), ValueError)
        self.assertEqual(sample.exception.__context__.args, integer.exception.args)

    def test_bad_exponent_preserves_active_exception(self):
        token = '1e+'
        try:
            raise LookupError('caller')
        except LookupError as caller:
            with self.assertRaises(ValueError) as sample:
                list(text_string_to_metric_families('m ' + token))
            context = sample.exception.__context__
            self.assertIs(type(context), ValueError)
            self.assertIs(context.__context__, caller)
            self.assertIsNone(sample.exception.__cause__)

    def test_escape_in_middle_of_mixed_label_list(self):
        from prometheus_client.openmetrics import parser as om

        sample = r'm{site="a","région"="b\"c",status="d"} 2' + '\n'
        for parse, text in ((text_string_to_metric_families, sample),
                            (om.text_string_to_metric_families, sample + '# EOF\n')):
            family, = parse(text)
            self.assertEqual(list(family.samples[0].labels.items()),
                             [('site', 'a'), ('région', 'b"c'), ('status', 'd')])

    def test_integer_conversion_uses_runtime_limit(self):
        from prometheus_client.openmetrics import parser as om_parser

        for digits in (640, 641, 5000):
            token = "9" * digits
            try:
                expected = int(token)
            except ValueError:
                expected = float(token)
            for template in ('m {}', 'm{{k="v"}} {}'):
                line = template.format(token) + "\n"
                for families in (text_string_to_metric_families(line),
                                 om_parser.text_string_to_metric_families(line + "# EOF\n")):
                    with self.subTest(digits=digits, template=template):
                        actual = list(families)[0].samples[0].value
                        self.assertIs(type(actual), type(expected))
                        self.assertEqual(actual, expected)

    def test_scanner_accepts_collections_of_delimiters(self):
        from prometheus_client.parser import _next_unquoted_char

        for delimiters in ('{', ('{',), ['{'], {'{'}):
            self.assertEqual(_next_unquoted_char('"{"a{', delimiters), 4)
            self.assertEqual(_next_unquoted_char('a{b', delimiters, -3), -2)

    def test_value_and_timestamp_whitespace(self):
        from prometheus_client.parser import _parse_value_and_timestamp

        self.assertEqual(_parse_value_and_timestamp(' 1\t2'), (1, 0.002))
        self.assertEqual(_parse_value_and_timestamp('1\v'), (1, None))
        with self.assertRaises(ValueError):
            _parse_value_and_timestamp('1\t2 ')

    def test_parser_functions_remain_generators(self):
        import inspect

        from prometheus_client.parser import text_fd_to_metric_families

        self.assertTrue(inspect.isgeneratorfunction(text_string_to_metric_families))
        self.assertTrue(inspect.isgeneratorfunction(text_fd_to_metric_families))

    def test_fast_labels_require_complete_input(self):
        from prometheus_client.parser import parse_labels

        for openmetrics in (False, True):
            self.assertEqual(parse_labels(' a="1", b = "2" ', openmetrics), {"a": "1", "b": "2"})
            self.assertEqual(parse_labels('a="1","région"="2",b="3"', openmetrics),
                             {"a": "1", "région": "2", "b": "3"})
            for text in ('?a="1"', 'a="1" b="2"', 'a="1",?b="2"', 'a="1"tail',
                         'a="1","région"="2","a"="3"', '"a"="1",a="2"', 'a="1",__bad="2"'):
                with self.subTest(text=text, openmetrics=openmetrics), self.assertRaises(ValueError):
                    parse_labels(text, openmetrics)
        self.assertEqual(parse_labels('a="1",'), {"a": "1"})
        with self.assertRaises(ValueError):
            parse_labels('a="1",', openmetrics=True)

    def test_escaped_quote_before_first_delimiter(self):
        from prometheus_client.parser import _next_unquoted_char

        text = 'a="x' + chr(92) + '"}y"}'
        self.assertEqual(_next_unquoted_char(text, '}'), len(text) - 1)

    def test_ordinary_and_quoted_label_tokens_share_validation(self):
        from prometheus_client import parser, validation

        legacy = validation.get_legacy_validation()
        try:
            for enable in (False, True):
                if enable:
                    validation.enable_legacy_validation()
                else:
                    validation.disable_legacy_validation()
                for openmetrics in (False, True):
                    text = 'a = "b", "a,b=c}" = "v{1}", z="last"'
                    with self.subTest(legacy=enable, openmetrics=openmetrics):
                        if enable:
                            with self.assertRaisesRegex(ValueError, '^Invalid labels:'):
                                parser.parse_labels(text, openmetrics)
                        else:
                            self.assertEqual(list(parser.parse_labels(text, openmetrics).items()),
                                             [('a', 'b'), ('a,b=c}', 'v{1}'), ('z', 'last')])
                        bad = 'a = "b", "a"="duplicate"'
                        with self.assertRaises(ValueError) as err:
                            parser.parse_labels(bad, openmetrics)
                        self.assertEqual(err.exception.args, ('Invalid labels: ' + bad,))
        finally:
            if legacy:
                validation.enable_legacy_validation()
            else:
                validation.disable_legacy_validation()

    def test_tabs(self):
        families = text_string_to_metric_families("""#\tTYPE\ta\tcounter
#\tHELP\ta\thelp
a\t1
""")
        self.assertEqualMetrics([CounterMetricFamily("a", "help", value=1)], list(families))

    def test_labels_with_curly_braces(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a help
a{foo="bar", bar="b{a}z"} 1
""")
        metric_family = CounterMetricFamily("a", "help", labels=["foo", "bar"])
        metric_family.add_metric(["bar", "b{a}z"], 1)
        self.assertEqualMetrics([metric_family], list(families))

    def test_empty_help(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a
a 1
""")
        self.assertEqualMetrics([CounterMetricFamily("a", "", value=1)], list(families))

    def test_labels_and_infinite(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a help
a{foo="bar"} +Inf
a{foo="baz"} -Inf
""")
        metric_family = CounterMetricFamily("a", "help", labels=["foo"])
        metric_family.add_metric(["bar"], float('inf'))
        metric_family.add_metric(["baz"], float('-inf'))
        self.assertEqualMetrics([metric_family], list(families))

    def test_spaces(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a help
a{ foo = "bar" } 1
a\t\t{\t\tfoo\t\t=\t\t"baz"\t\t}\t\t2
a   {    foo   =  "buz"   }    3
a\t {  \t foo\t = "biz"\t  } \t 4
a \t{\t foo   = "boz"\t}\t 5
a{foo="bez"}6
""")
        metric_family = CounterMetricFamily("a", "help", labels=["foo"])
        metric_family.add_metric(["bar"], 1)
        metric_family.add_metric(["baz"], 2)
        metric_family.add_metric(["buz"], 3)
        metric_family.add_metric(["biz"], 4)
        metric_family.add_metric(["boz"], 5)
        metric_family.add_metric(["bez"], 6)
        self.assertEqualMetrics([metric_family], list(families))

    def test_commas(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a help
a{foo="bar",} 1
a{foo="baz",  } 1
# TYPE b counter
# HELP b help
b{,} 2
# TYPE c counter
# HELP c help
c{  ,} 3
# TYPE d counter
# HELP d help
d{,  } 4
""")
        a = CounterMetricFamily("a", "help", labels=["foo"])
        a.add_metric(["bar"], 1)
        a.add_metric(["baz"], 1)
        b = CounterMetricFamily("b", "help", value=2)
        c = CounterMetricFamily("c", "help", value=3)
        d = CounterMetricFamily("d", "help", value=4)
        self.assertEqualMetrics([a, b, c, d], list(families))

    def test_multiple_trailing_commas(self):
        text = """# TYPE a counter
# HELP a help
a{foo="bar",, } 1
"""
        self.assertRaises(ValueError,
                          lambda: list(text_string_to_metric_families(text)))

    def test_quoted_empty_label_name(self):
        text = """# TYPE a counter
# HELP a help
a{""="bar"} 1
"""
        self.assertRaises(ValueError,
                          lambda: list(text_string_to_metric_families(text)))

    def test_empty_brackets(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a help
a{} 1
""")
        self.assertEqualMetrics([CounterMetricFamily("a", "help", value=1)], list(families))

    def test_nan(self):
        families = text_string_to_metric_families("""a NaN
""")
        # Can't use a simple comparison as nan != nan.
        self.assertTrue(math.isnan(list(families)[0].samples[0][2]))

    def test_empty_label(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a help
a{foo="bar"} 1
a{foo=""} 2
""")
        metric_family = CounterMetricFamily("a", "help", labels=["foo"])
        metric_family.add_metric(["bar"], 1)
        metric_family.add_metric([""], 2)
        self.assertEqualMetrics([metric_family], list(families))

    def test_label_escaping(self):
        for escaped_val, unescaped_val in [
            ('foo', 'foo'),
            ('\\foo', '\\foo'),
            ('\\\\foo', '\\foo'),
            ('foo\\\\', 'foo\\'),
            ('\\\\', '\\'),
            ('\\n', '\n'),
            ('\\\\n', '\\n'),
            ('\\\\\\n', '\\\n'),
            ('\\"', '"'),
            ('\\\\\\"', '\\"')]:
            families = list(text_string_to_metric_families("""
# TYPE a counter
# HELP a help
a{foo="%s",bar="baz"} 1
""" % escaped_val))
            metric_family = CounterMetricFamily(
                "a", "help", labels=["foo", "bar"])
            metric_family.add_metric([unescaped_val, "baz"], 1)
            self.assertEqualMetrics([metric_family], list(families))

    def test_help_escaping(self):
        for escaped_val, unescaped_val in [
            ('foo', 'foo'),
            ('\\foo', '\\foo'),
            ('\\\\foo', '\\foo'),
            ('foo\\', 'foo\\'),
            ('foo\\\\', 'foo\\'),
            ('\\n', '\n'),
            ('\\\\n', '\\n'),
            ('\\\\\\n', '\\\n'),
            ('\\"', '\\"'),
            ('\\\\"', '\\"'),
            ('\\\\\\"', '\\\\"')]:
            families = list(text_string_to_metric_families("""
# TYPE a counter
# HELP a %s
a{foo="bar"} 1
""" % escaped_val))
            metric_family = CounterMetricFamily("a", unescaped_val, labels=["foo"])
            metric_family.add_metric(["bar"], 1)
            self.assertEqualMetrics([metric_family], list(families))

    def test_escaping(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a he\\n\\\\l\\tp
a{foo="b\\"a\\nr"} 1
a{foo="b\\\\a\\z"} 2
""")
        metric_family = CounterMetricFamily("a", "he\n\\l\\tp", labels=["foo"])
        metric_family.add_metric(["b\"a\nr"], 1)
        metric_family.add_metric(["b\\a\\z"], 2)
        self.assertEqualMetrics([metric_family], list(families))

    def test_timestamps(self):
        families = text_string_to_metric_families("""# TYPE a counter
# HELP a help
a{foo="bar"} 1\t000
# TYPE b counter
# HELP b help
b 2  1234567890
b 88   1234566000   
""")
        a = CounterMetricFamily("a", "help", labels=["foo"])
        a.add_metric(["bar"], 1, timestamp=0)
        b = CounterMetricFamily("b", "help")
        b.add_metric([], 2, timestamp=1234567.89)
        b.add_metric([], 88, timestamp=1234566)
        self.assertEqualMetrics([a, b], list(families))

    def test_roundtrip(self):
        text = """# HELP go_gc_duration_seconds A summary of the GC invocation durations.
# TYPE go_gc_duration_seconds summary
go_gc_duration_seconds{quantile="0"} 0.013300656000000001
go_gc_duration_seconds{quantile="0.25"} 0.013638736
go_gc_duration_seconds{quantile="0.5"} 0.013759906
go_gc_duration_seconds{quantile="0.75"} 0.013962066
go_gc_duration_seconds{quantile="1"} 0.021383540000000003
go_gc_duration_seconds_sum 56.12904785
go_gc_duration_seconds_count 7476.0
# HELP go_goroutines Number of goroutines that currently exist.
# TYPE go_goroutines gauge
go_goroutines 166.0
# HELP prometheus_local_storage_indexing_batch_duration_milliseconds Quantiles for batch indexing duration in milliseconds.
# TYPE prometheus_local_storage_indexing_batch_duration_milliseconds summary
prometheus_local_storage_indexing_batch_duration_milliseconds{quantile="0.5"} NaN
prometheus_local_storage_indexing_batch_duration_milliseconds{quantile="0.9"} NaN
prometheus_local_storage_indexing_batch_duration_milliseconds{quantile="0.99"} NaN
prometheus_local_storage_indexing_batch_duration_milliseconds_sum 871.5665949999999
prometheus_local_storage_indexing_batch_duration_milliseconds_count 229.0
# HELP process_cpu_seconds_total Total user and system CPU time spent in seconds.
# TYPE process_cpu_seconds_total counter
process_cpu_seconds_total 29323.4
# HELP process_virtual_memory_bytes Virtual memory size in bytes.
# TYPE process_virtual_memory_bytes gauge
process_virtual_memory_bytes 2.478268416e+09
# HELP prometheus_build_info A metric with a constant '1' value labeled by version, revision, and branch from which Prometheus was built.
# TYPE prometheus_build_info gauge
prometheus_build_info{branch="HEAD",revision="ef176e5",version="0.16.0rc1"} 1.0
# HELP prometheus_local_storage_chunk_ops_total The total number of chunk operations by their type.
# TYPE prometheus_local_storage_chunk_ops_total counter
prometheus_local_storage_chunk_ops_total{type="clone"} 28.0
prometheus_local_storage_chunk_ops_total{type="create"} 997844.0
prometheus_local_storage_chunk_ops_total{type="drop"} 1.345758e+06
prometheus_local_storage_chunk_ops_total{type="load"} 1641.0
prometheus_local_storage_chunk_ops_total{type="persist"} 981408.0
prometheus_local_storage_chunk_ops_total{type="pin"} 32662.0
prometheus_local_storage_chunk_ops_total{type="transcode"} 980180.0
prometheus_local_storage_chunk_ops_total{type="unpin"} 32662.0
# HELP "my.utf8.metric.#{}=" A fancy metric with dots.
# TYPE "my.utf8.metric.#{}=" summary
{"my.utf8.metric.#{}=",quantile="0"} 0.013300656000000001
{"my.utf8.metric.#{}=",quantile="0.25"} 0.013638736
{"my.utf8.metric.#{}=",quantile="0.5"} 0.013759906
{"my.utf8.metric.#{}=",quantile="0.75"} 0.013962066
{"my.utf8.metric.#{}=",quantile="1"} 0.021383540000000003
{"my.utf8.metric.#{}=_sum"} 56.12904785
{"my.utf8.metric.#{}=_count"} 7476.0
"""
        families = list(text_string_to_metric_families(text))

        class TextCollector:
            def collect(self):
                return families

        registry = CollectorRegistry()
        registry.register(TextCollector())
        self.assertEqual(text.encode('utf-8'), generate_latest(registry, ALLOWUTF8))


HAS_BENCHMARK = importlib.util.find_spec("pytest_benchmark") is not None

if HAS_BENCHMARK:
    def test_benchmark_text_string_to_metric_families(benchmark):
        text = """# HELP go_gc_duration_seconds A summary of the GC invocation durations.
# TYPE go_gc_duration_seconds summary
go_gc_duration_seconds{quantile="0"} 0.013300656000000001
go_gc_duration_seconds{quantile="0.25"} 0.013638736
go_gc_duration_seconds{quantile="0.5"} 0.013759906
go_gc_duration_seconds{quantile="0.75"} 0.013962066
go_gc_duration_seconds{quantile="1"} 0.021383540000000003
go_gc_duration_seconds_sum 56.12904785
go_gc_duration_seconds_count 7476.0
# HELP go_goroutines Number of goroutines that currently exist.
# TYPE go_goroutines gauge
go_goroutines 166.0
# HELP prometheus_local_storage_indexing_batch_duration_milliseconds Quantiles for batch indexing duration in milliseconds.
# TYPE prometheus_local_storage_indexing_batch_duration_milliseconds summary
prometheus_local_storage_indexing_batch_duration_milliseconds{quantile="0.5"} NaN
prometheus_local_storage_indexing_batch_duration_milliseconds{quantile="0.9"} NaN
prometheus_local_storage_indexing_batch_duration_milliseconds{quantile="0.99"} NaN
prometheus_local_storage_indexing_batch_duration_milliseconds_sum 871.5665949999999
prometheus_local_storage_indexing_batch_duration_milliseconds_count 229.0
# HELP process_cpu_seconds_total Total user and system CPU time spent in seconds.
# TYPE process_cpu_seconds_total counter
process_cpu_seconds_total 29323.4
# HELP process_virtual_memory_bytes Virtual memory size in bytes.
# TYPE process_virtual_memory_bytes gauge
process_virtual_memory_bytes 2.478268416e+09
# HELP prometheus_build_info A metric with a constant '1' value labeled by version, revision, and branch from which Prometheus was built.
# TYPE prometheus_build_info gauge
prometheus_build_info{branch="HEAD",revision="ef176e5",version="0.16.0rc1"} 1.0
# HELP prometheus_local_storage_chunk_ops_total The total number of chunk operations by their type.
# TYPE prometheus_local_storage_chunk_ops_total counter
prometheus_local_storage_chunk_ops_total{type="clone"} 28.0
prometheus_local_storage_chunk_ops_total{type="create"} 997844.0
prometheus_local_storage_chunk_ops_total{type="drop"} 1.345758e+06
prometheus_local_storage_chunk_ops_total{type="load"} 1641.0
prometheus_local_storage_chunk_ops_total{type="persist"} 981408.0
prometheus_local_storage_chunk_ops_total{type="pin"} 32662.0
prometheus_local_storage_chunk_ops_total{type="transcode"} 980180.0
prometheus_local_storage_chunk_ops_total{type="unpin"} 32662.0
# TYPE hist histogram
# HELP hist help
hist_bucket{le="1"} 0
hist_bucket{le="+Inf"} 3
hist_count 3
hist_sum 2
"""

        @benchmark
        def _():
            # We need to convert the generator to a full list in order to
            # accurately measure the time to yield everything.
            return list(text_string_to_metric_families(text))


if __name__ == '__main__':
    unittest.main()
