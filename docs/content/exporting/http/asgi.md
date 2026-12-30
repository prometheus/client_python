---
title: ASGI
weight: 3
---

To use Prometheus with [ASGI](http://asgi.readthedocs.org/en/latest/), there is
`make_asgi_app` which creates an ASGI application.

```python
from prometheus_client import make_asgi_app

app = make_asgi_app()
```
Such an application can be useful when integrating Prometheus metrics with ASGI
apps.

By default, the ASGI application will respect `Accept-Encoding:gzip` headers used by Prometheus
and compress the response if such a header is present. This behaviour can be disabled by passing 
`disable_compression=True` when creating the app, like this:

```python
app = make_asgi_app(disable_compression=True)
```

## API Reference

### `make_asgi_app(registry=REGISTRY, disable_compression=False)`

Creates an ASGI application callable that serves metrics from a registry.

It returns a callable object (rather than a bare function) so ASGI frameworks such as Starlette
and FastAPI treat it as a raw ASGI application when registered with
`app.add_route("/metrics", make_asgi_app())`, without the trailing-slash redirect produced by
`app.mount("/metrics", ...)`.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `registry` | `Collector` | `REGISTRY` | Registry to serve metrics from. |
| `disable_compression` | `bool` | `False` | If `True`, never gzip the response even if the client sends `Accept-Encoding: gzip`. |

```python
from prometheus_client import CollectorRegistry, make_asgi_app

registry = CollectorRegistry()
app = make_asgi_app(registry=registry, disable_compression=True)
```
