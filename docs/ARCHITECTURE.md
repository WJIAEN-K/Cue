# Architecture

```text
Browser / CLI
      |
Authenticated FastAPI API
      |
SQLite store + encrypted connections
      |
Single scheduler / durable task state machine
      |
Share sources                      Transfer adapters
PanSou / JSON / gateway / import   Guangya native share restore
      |
Public Douban watchlist -> baseline -> incremental watchlist -> search queue
```

The web app is bundled vanilla HTML/CSS/JS: no build server, CDN, analytics or
third-party asset requests. CLI calls the same API and does not start a second worker.
The backend uses one worker and a POSIX lock for exclusive ownership of a data
directory. Do not start Uvicorn with multiple workers against one data directory.

Tasks are unique by `(share_key, downloader_id)`. Claiming uses a SQLite immediate
transaction before any side effects. Submission ambiguity is retained rather than
retried. Remote completion and nonempty media file evidence are stored separately.
Initial Douban ingestion and baseline flag update share a transaction.

Connection configuration is Fernet-encrypted as one value. The 0600 master key
stays outside the repository. API read responses omit service tokens; validation
errors do not echo submitted payloads. Store file paths and media resource names
are local user data; do not include them in public bug reports without review.

## Extensions

Source adapters implement `search(query) -> list[resource]` and return validated share URLs.
Guangya uses `prepare(folder)`, `submit_share(share_url, folder)`, `status(folder)`,
`media_files(folder)` and `close()`. Only validated Guangya shares are eligible for search,
copying and ingestion. Automatic tasks store encrypted fallback URLs. If a source is
unavailable before submission, the engine can select another eligible Guangya share.
CD2 supports read-only browsing of mounted directories.

Keep private integrations outside the public source repository. Do not load
arbitrary remote Python code through configuration. New public adapters need
isolated protocol tests and explicit secret-redaction handling.
