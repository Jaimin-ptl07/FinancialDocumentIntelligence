"""Real report processing against a fake Azure (epic E2, #15).

* `fake_azure`: an HTTP server answering as Azure Document Intelligence, Azure
  OpenAI and the vector store, and failing when a scenario tells it to.
* `cluster`: throwaway containers of this working tree (workers, APIs, relays)
  and the services they need, which a scenario can kill, stop and start.
* `stores`: what that system's Postgres, MinIO and RabbitMQ hold.
* `worker_app`, `api_app`: the product's apps with the embedder and the vector
  store replaced by `stand_ins` (`patches` does it); nothing else of the product is.
* `outcomes`: what a scenario waits for and checks about a Report.
* `serve`: a cluster that stays up for the browser test of the web app.
* `report`: the made-up annual report all of it reads.

`worker_app`, `api_app`, `patches` and `stand_ins` are imported inside the
containers, whose image has no test dependencies.
"""
