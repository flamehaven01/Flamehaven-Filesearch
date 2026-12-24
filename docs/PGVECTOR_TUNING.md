# PostgreSQL and pgvector

With `POSTGRES_ENABLED=true` documents are stored in PostgreSQL instead of `PERSIST_PATH`. With `VECTOR_BACKEND=postgres` the database also compares the vectors, with an HNSW index of the [pgvector](https://github.com/pgvector/pgvector) extension.

```bash
pip install "flamehaven-filesearch[api,postgres]"

export POSTGRES_ENABLED=true
export POSTGRES_DSN="postgresql://user:password@host:5432/filesearch"
export VECTOR_BACKEND=postgres
```

The tables, the index and the extension are created at the first start. The database user needs the right to run `CREATE EXTENSION vector`, or an administrator runs it once before.

Use it when several servers share one set of documents. For one server the files and the vectors in memory are simpler. Documents are held in the memory of each server in both cases.

## Settings of the index

| Variable | Default | Higher means |
|---|---|---|
| `VECTOR_HNSW_M` | 16 | Better results, larger index |
| `VECTOR_HNSW_EF_CONSTRUCTION` | 200 | Better index, slower to build |
| `VECTOR_HNSW_EF_SEARCH` | 50 | Better results, slower search |

`VECTOR_HNSW_EF_SEARCH` works after a restart of the server. The other two count when the index is created; for an existing one rebuild it after the change, see below.

An HNSW index is approximate: it can miss a similar document. With pgvector 0.8 or newer a search goes on until it has enough results of the requested store; older versions can return too few when the store is a small part of the table.

There are no measured numbers for these settings here. Measure with your own documents before you change them.

## Maintenance

```bash
# after changing M or EF_CONSTRUCTION; searches wait until it is done
curl -X POST http://localhost:8000/api/admin/vector/reindex -H "Authorization: Bearer $FLAMEHAVEN_ADMIN_KEY"
# after many deletions; autovacuum does the same in time
curl -X POST http://localhost:8000/api/admin/vector/vacuum -H "Authorization: Bearer $FLAMEHAVEN_ADMIN_KEY"
# size of the table and its indexes
curl http://localhost:8000/api/admin/vector/stats -H "Authorization: Bearer $FLAMEHAVEN_ADMIN_KEY"
```

## When the database does not answer

A connection is tried three times. After 5 failures in a row the server stops asking the database for 60 seconds ("Circuit breaker is OPEN" in the log), then tries again by itself. In this time searches use what is in memory, and uploads report an error.
