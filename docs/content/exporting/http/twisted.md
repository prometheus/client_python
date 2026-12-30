---
title: Twisted
weight: 1
---

To use prometheus with [twisted](https://twistedmatrix.com/), there is `MetricsResource` which exposes metrics as a twisted resource.

```python
from prometheus_client.twisted import MetricsResource
from twisted.web.server import Site
from twisted.web.resource import Resource
from twisted.internet import reactor

root = Resource()
root.putChild(b'metrics', MetricsResource())

factory = Site(root)
reactor.listenTCP(8000, factory)
reactor.run()
```

## API Reference

### `MetricsResource(registry=REGISTRY)`

A `twisted.web.wsgi.WSGIResource` subclass (imported from `prometheus_client.twisted`) that
serves metrics from a registry using `make_wsgi_app` on Twisted's `reactor` thread pool.

Because it is a real `WSGIResource` subclass, it can be subclassed further like other Twisted
resources.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `registry` | `Collector` | `REGISTRY` | Registry to serve metrics from. |

```python
from prometheus_client import CollectorRegistry
from prometheus_client.twisted import MetricsResource

registry = CollectorRegistry()
resource = MetricsResource(registry=registry)
```