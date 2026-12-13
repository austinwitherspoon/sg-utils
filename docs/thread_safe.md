# Sharing a connection across threads

A regular `shotgun_api3.Shotgun` connection is not thread-safe. If two threads use the same
connection at the same time, requests can fail or mix up.

{class}`~sg_tools.ThreadSafeShotgun` solves this. It is a subclass of `Shotgun` that takes the
same arguments and has the same methods, so you can drop it in anywhere a `Shotgun` is expected:

```python
import os

from sg_tools import ThreadSafeShotgun

sg = ThreadSafeShotgun(
    os.environ["SG_URL"],
    script_name=os.environ["SG_SCRIPT_NAME"],
    api_key=os.environ["SG_API_KEY"],
)
```

## How it works

- Every public `Shotgun` method (`find`, `find_one`, `create`, `update`, `batch`, `upload`,
  `schema_read`, and so on) runs on an internal thread pool and waits for the result.
- On the first request, the client logs in once and gets a session token.
- Each worker thread creates its own `Shotgun` connection using that session token. Workers
  never share connections, and all requests use the same session.
- At most `max_workers` requests (default {data}`~sg_tools.DEFAULT_MAX_WORKERS`, 10) run at
  once. Extra calls wait for a free worker, which helps avoid hitting the site's rate limits.

## Querying from many threads

Share one `ThreadSafeShotgun` across all your threads:

```python
from concurrent.futures import ThreadPoolExecutor


def shot_code(shot_id: int) -> str | None:
    shot = sg.find_one("Shot", [["id", "is", shot_id]], ["code"])
    return shot["code"] if shot else None


with ThreadPoolExecutor(max_workers=32) as pool:
    codes = list(pool.map(shot_code, range(1, 1001)))
```

Even with 32 caller threads, only `max_workers` requests run at the same time. You can change
that limit when creating the client:

```python
sg = ThreadSafeShotgun(url, script_name=name, api_key=key, max_workers=4)
```

## Sessions

Your credentials are only used to get a session token. You can also pass an existing session
with `session_token=...`.

If the session expires, the client fetches a new token and retries the failed call once. If you
created the client with a `session_token` directly, it cannot refresh the session and raises
{class}`~shotgun_api3.AuthenticationFault` instead.

## Settings and cleanup

- `add_user_agent`, `reset_user_agent`, and `set_session_uuid` apply to every worker connection
  on its next request.
- `close()` closes each worker's connection before its next request; connections reopen
  automatically when needed.
- `shutdown()` stops the worker threads. Any API call after `shutdown()` raises `RuntimeError`.
  You can also use `with` to shut down automatically:

```python
with ThreadSafeShotgun(url, script_name=name, api_key=key) as sg:
    projects = sg.find("Project", [], ["name"])
```
