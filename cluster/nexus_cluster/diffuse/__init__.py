"""Diffuse's image server (N1 in the Diffuse Design doc): Proton's node graphs, run with diffusers on the GPU node.

Proton sends a whole graph to /img/v1/runs through the coordinator's gateway (server/gateway.py); this server checks
it against the v1 catalogue (catalogue.json, which Proton keeps as its test fixture), runs only what the output nodes
need, keeps each node's result keyed by its type, values and inputs so a new seed reruns only the sampler and the
decode, and streams progress, previews and images back as server-sent events.

  graph.py    parsing, checking and planning a graph; cache keys (no PyTorch)
  library.py  the model folders and each file's family, from its safetensors header (no PyTorch)
  nodes.py    the nodes, on diffusers
  engine.py   the queue, the cache, the events
  server.py   the HTTP API under /img/v1
"""
