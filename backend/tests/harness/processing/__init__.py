"""Real report processing against a fake Azure (epic E2, #15).

* `fake_azure`: an HTTP server answering as Azure Document Intelligence, Azure
  OpenAI and the vector store, and failing when a scenario tells it to.
* `cluster`: throwaway containers of this working tree (workers, APIs, relays)
  and the services they need, which a scenario can kill, stop and start.
* `worker_app`: the worker's Celery app with the embedder and the vector store
  replaced by `stand_ins`; nothing else of the product is.
* `report`: the made-up annual report all of it reads.

`stand_ins` and `worker_app` are imported inside the containers, whose image
has no test dependencies.
"""
