# ADR 0022: The Qdrant server and the vector collection

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

[ADR 0002](0002-storage-responsibilities.md) gives the vectors to Qdrant, and PostgreSQL decides which build is
active. Vectors of several repositories, and of two builds of one repository, exist at the same time. A
search must never mix them. Qdrant starts without a password by default, and its Python client has no limit
for the time of a whole request.

## Decision

### Server

1. **Version 1.20.4**, as the image that runs without root rights, pinned by digest. The client is
   `qdrant-client` 1.20.1. Version 1.21.0 was 12 days old, and a
   [report](https://github.com/qdrant/qdrant/issues/12420) describes worse results for collections with
   payload indexes, which ours is.
2. Development and tests use two servers with different keys. The development server keeps its data in a
   volume. The test server keeps it in memory. Its key is `test`, so the development server rejects tests
   that reach it by mistake. CI needs no secret.
3. Both accept connections only from this computer, on the ports 6333 and 6343. CORS is off, so a website
   in a browser cannot read from them. Telemetry is off. The gRPC port is not published.
4. The development server does not start without `CODERAG_QDRANT_API_KEY`. Its container checks this, and
   not Compose, which would otherwise reject every command, also for PostgreSQL. Qdrant starts only when it
   is named or its profile is used.

### Collection

| Setting | Value |
|---|---|
| Name | `code_chunks`, one for all repositories |
| Vectors | 384 dimensions, cosine, 32-bit numbers |
| Point ID | UUIDv5 with the build ID as namespace and the chunk identity as name |
| Payload | `repository` (SHA-256 of the normalized URL), `build`, `chunk` (the chunk identity), `embedding_input_hash` |
| Payload indexes | Keyword indexes on `repository`, marked as the tenant, and on `build` |
| Metadata | Application, schema version, embedding model and revision, and `state` |

5. A build has a random ID, so a new one always has other point IDs, also for the same commit. It cannot
   overwrite the active one. Storing the same chunk of the same build again gives the same ID.
6. `BuildVectors` needs the repository and the build to be created, and adds both to every filter. There is no
   other way to store or search. Qdrant can enforce a tenant filter itself only from version 1.21.
7. The payload has only IDs and hashes. Other text in their place is rejected.

### Creating and checking

8. Creating the collection and its indexes takes several requests. The collection is created with the state
   `incomplete`, and becomes `ready` after its indexes were checked. Only a ready collection may get points.
9. An interrupted creation is continued only if the collection has the metadata of this application, fitting
   settings and no points. An index that exists with other settings is an error there too, because creating it
   again would replace it.
10. Everything else that differs is an `IncompatibleCollectionError`: dimensions, distance, number type,
    quantization, sparse vectors, metadata with another value or JSON type, or a missing or different index of a
    ready collection. Nothing is changed, deleted or created again. The owner has to decide what happens with
    the data.
11. Several processes can do this at once. Creating the same collection or index twice is harmless, and the
    points are counted before the state is read, so a process that is slower sees `ready`.

### Waiting for a new collection

Qdrant 1.20.4 lists a new collection shortly before it activates its shard. Until then, counting points and
reading the collection fail with the error 500, which can also have other causes. In a probe, a second client saw
this in 3 of 120 creations.

- **What is asked:** `GET /collections/{name}/cluster`, `collection_cluster_info` in the client. It also works
  while the shard is inactive, and on a server without clustering. An unknown collection gives 404, and a missing
  key 401. This was checked with the pinned server and in its source code. The answer has the state of each shard:

  ```json
  {"result": {"peer_id": 1, "shard_count": 1,
              "local_shards": [{"shard_id": 0, "points_count": 0, "state": "Active"}],
              "remote_shards": [], "shard_transfers": []}, "status": "ok", "time": 0.0003}
  ```
- **When:** at the first look, and again after creating the collection or after the conflict 409 because another
  process created it. Nothing else is asked about the collection before every shard is `Active`.
- **How long:** only the state `Initializing` is asked for again, 0.05 seconds after each answer. Any other state,
  a collection without shards, and every error of a request end the waiting at once.
- **Not a retry:** these requests only read, and a request that failed is never sent again. A collection that stays
  inactive gives a `VectorStoreTimeoutError`.

### Time limits and retries

12. `CODERAG_QDRANT_TIMEOUT_SECONDS`, 10 by default, limits **one whole request**: connecting, sending,
    waiting and receiving together. The timeout of HTTPX starts again with every piece of data, so a server
    that sends one byte every 9 seconds would never reach it. `TimedTransport` has one end for all of them,
    and its time starts when the request does. Every request opens its own connection. A pool would add a wait
    for a free one, and its usual size of 10 would be another limit. So nothing here limits how many requests
    run at once, and the callers decide this.
13. The limit does not include work in Python before and after the request, such as building its JSON. An
    operation with several requests can take longer. **`prepare_collection` is the exception:** all its requests
    and waits share one limit of `CODERAG_QDRANT_TIMEOUT_SECONDS`, which starts with its first request. It sends
    at most 10 requests, and while Qdrant activates the collection up to 20 more for each second, so about 210
    with the default of 10 seconds.
14. The client stops waiting, but the server may still finish the request. After a timeout, a change may have
    been made or not. Repeating it is safe, because the IDs are the same.
15. **No failed request is repeated automatically.** Issue 48 decides about retries. HTTPX and HTTPCore have none here,
    and `upsert` sends one request. `upload_points` and `upload_collection` of the client repeat failed requests
    up to three times and wait without a limit if the server is busy, so a test forbids them.
16. The version check of the client is off. It runs in a thread outside the transport, uses proxies from the
    environment and only warns. `check_server` has the same rule inside the limits, and a version that
    does not fit is an error.

### The API key

17. The key is sent without encryption, so the host is fixed to `127.0.0.1` and is not a setting. Proxies from
    the environment are ignored, and redirects are not followed. Both would receive the key.
18. Errors of the client are replaced and not shown, because they refer to the request with its headers. A
    key with characters that cannot be sent is rejected before, because the HTTP library would repeat it.
19. A server gets the key with every request and could send it back. So no text from the server is part of an
    error, not even its version. Importing the transport sets the loggers `httpcore.connection` and
    `httpcore.http11` to the level INFO, because at DEBUG they write the headers of answers to the log.

## Measurements

Laptop with a Ryzen 7 5700U, Docker Desktop with 7.4 GiB. **The vectors are synthetic:** random points around
2,000 random centers, 33,747 for each build, as many as FastAPI has chunks. Requests had 64 points. Two runs,
each with an empty volume:

| State | RAM of the container | Of this without files | Disk |
|---|---|---|---|
| Idle, no collection | 81 to 82 MiB | 76 MiB | 0 |
| Empty collection | 85 to 86 MiB | 78 MiB | 1 MiB |
| One build | 148 to 169 MiB | 137 to 158 MiB | 106 MiB |
| Two builds | 270 to 303 MiB | 157 to 179 MiB | 181 to 239 MiB |
| Two builds after a restart | 120 to 143 MiB | 112 to 114 MiB | 181 MiB |
| **Peak while storing** | 306 MiB | 205 MiB | not measured |

- RAM is the number of `docker stats`, which leaves out file data that was not used lately. With all cached files,
  the peak was 547 MiB. Linux can free that cache when it needs memory.
- Files can be larger than the space they use. `du --apparent-size` showed up to 838 MiB.
- Storing a build took 23 to 29 seconds, and the slowest request 0.18 seconds.
- After a restart and after killing the server, all 67,494 points were there, and 202 of 202 searches gave the same
  10 results. The server was idle when it was killed. Killing it during a write was not tested.
- 202 searches with 50 results each returned no point of the other build.
- One build had no vector index (HNSW), because each of the 8 segments was below 10,000 KB. Qdrant then
  compares all vectors, which is exact. With two builds the index existed. Its accuracy is part of M4.

Creating a collection at the same time: 8 callers, 60 new collections for each run, two runs. All 960 calls
succeeded without an error 500, and the slowest took 0.29 seconds. Three calls had to wait for the activation.
Each run opens about 4,300 connections, because many more would use up the network ports of Windows
([issue 54](https://github.com/AyushYadav-rgb477/coderag-intelligence/issues/54)).

## Alternatives

- **One collection for each repository:** separates them even without a filter, but each one needs its own
  memory and files. Qdrant recommends one shared collection.
- **The chunk identity as point ID:** a new build would overwrite the active one.
- **Random point IDs:** repeating a request would store a chunk twice.
- **The normal timeout of the client:** less code, but no limit for a slow answer.
- **Repeat a read after an error 500:** hides other errors of the server.
- **The gRPC interface:** has a limit for the whole request, but needs another published port.
- **Create an incompatible collection again:** convenient, but would delete vectors that took an hour to
  calculate.

## Consequences

- A new embedding model or schema version needs a decision about the existing collection. Nothing moves or
  deletes it yet.
- Mistakes in code that uses the client directly could still mix builds. Use `BuildVectors`.
- Nothing deletes old builds yet. Issue 48 adds this.
- A deployment with several containers (M13) needs a host setting, and then encryption or a private network.
- `httpx` and `httpcore` are imported directly, although only `qdrant-client` requires them. The lockfile pins
  both. Check `TimedTransport` when they are upgraded.
