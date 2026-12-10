# Restarting the labeling server in a new allocation

The server runs inside whatever Slurm job you started it from, so it dies when that allocation ends.
Your labels are safe — the database lives on `/projects` and every annotation commits when you save
it — but the server itself has to be restarted.

```bash
cd /projects/helmetlab1/Label-Software
nohup uv run --quiet label > instance/server.log 2>&1 &
```

Then check it came up, and **look at the body, not just the status code** — an unreachable server
still returns HTTP 200 with the single-page app's `index.html`, which is what produces
`JSON.parse: unexpected character at line 1 column 1` in the browser:

```bash
curl -s "http://127.0.0.1:8888/api/export/stats?project_id=11"
```

You should see JSON with `labeledVideos`. If you get HTML, the server is not up yet — wait a few
seconds and try again.

## If it wedges mid-session

Symptom: the page stops loading, the process is alive but using no CPU. Cause is connection-pool
exhaustion — `instance/server.log` will show `QueuePool limit of size N ... connection timed out`.

The pool was enlarged on 2026-09-23 (`src/label_software/database.py`: 40 + 20, 10 s timeout,
pre-ping), which should absorb it. If it happens anyway, restart:

```bash
ps -u $USER -o pid,cmd | grep -E "uvicorn label_software|bin/label" | grep -v grep   # find PIDs
kill <pids>; sleep 4
cd /projects/helmetlab1/Label-Software && nohup uv run --quiet label > instance/server.log 2>&1 &
```

Back up first if you want to be careful — it takes a second:

```bash
cp -p instance/fall_detection.db "instance/backups/fall_detection.db.$(date +%Y%m%d-%H%M%S)"
```

## The underlying bug, still open

`GET /api/videos/{id}/frame-info` holds a database session for the whole request while the proxy for
a heavy video builds, and the frontend polls it. The bigger pool absorbs that rather than fixing it.
The real fix is to release the session before the slow proxy check. Not done yet — it is a genuine
code change and wanted a quiet moment.

## Backups

`instance/backups/` — one per restart, plus `fall_detection.db.alloc-end-*` taken before this
allocation expired.
