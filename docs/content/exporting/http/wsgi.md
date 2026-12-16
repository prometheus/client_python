---
title: WSGI
weight: 2
---

To use Prometheus with [WSGI](http://wsgi.readthedocs.org/en/latest/), there is
`make_wsgi_app` which creates a WSGI application.

```python
from prometheus_client import make_wsgi_app
from wsgiref.simple_server import make_server

app = make_wsgi_app()
httpd = make_server('', 8000, app)
httpd.serve_forever()
```

Such an application can be useful when integrating Prometheus metrics with WSGI
apps.

The method `start_wsgi_server` can be used to serve the metrics through the
WSGI reference implementation in a new thread.

```python
from prometheus_client import start_wsgi_server

start_wsgi_server(8000)
```

By default, the WSGI application will respect `Accept-Encoding:gzip` headers used by Prometheus
and compress the response if such a header is present. This behaviour can be disabled by passing
`disable_compression=True` when creating the app, like this:

```python
app = make_wsgi_app(disable_compression=True)
```

## API Reference

### `make_wsgi_app(registry=REGISTRY, disable_compression=False)`

Creates a WSGI application that serves metrics from a registry.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `registry` | `Collector` | `REGISTRY` | Registry to serve metrics from. |
| `disable_compression` | `bool` | `False` | If `True`, never gzip the response even if the client sends `Accept-Encoding: gzip`. |

```python
from prometheus_client import make_wsgi_app, CollectorRegistry

registry = CollectorRegistry()
app = make_wsgi_app(registry, disable_compression=True)
```

### `start_wsgi_server(port, addr='0.0.0.0', registry=REGISTRY, certfile=None, keyfile=None, client_cafile=None, client_capath=None, protocol=ssl.PROTOCOL_TLS_SERVER, client_auth_required=False, tls_min_version=None, tls_max_version=None)`

Starts a WSGI server serving metrics as a daemon thread. `start_http_server` is an alias for
this same function — they take identical parameters.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `port` | `int` | required | Port to listen on. |
| `addr` | `str` | `'0.0.0.0'` | Address to bind to. |
| `registry` | `Collector` | `REGISTRY` | Registry to serve metrics from. |
| `certfile` | `Optional[str]` | `None` | Path to a server certificate. Set together with `keyfile` to enable HTTPS. |
| `keyfile` | `Optional[str]` | `None` | Path to the private key for `certfile`. |
| `client_cafile` | `Optional[str]` | `None` | CA certificate file used to validate the client certificate when `client_auth_required=True`. |
| `client_capath` | `Optional[str]` | `None` | CA certificate directory, used the same way as `client_cafile`. |
| `protocol` | `int` | `ssl.PROTOCOL_TLS_SERVER` | SSL/TLS protocol version. |
| `client_auth_required` | `bool` | `False` | If `True`, require and validate a client certificate (mTLS). |
| `tls_min_version` | `Optional[ssl.TLSVersion]` | `None` | Minimum TLS version to accept. |
| `tls_max_version` | `Optional[ssl.TLSVersion]` | `None` | Maximum TLS version to accept. |

Returns a `(WSGIServer, threading.Thread)` tuple, which can be used to shut the server down:

```python
from prometheus_client import start_wsgi_server

server, t = start_wsgi_server(8000)
server.shutdown()
server.server_close()
t.join()
```