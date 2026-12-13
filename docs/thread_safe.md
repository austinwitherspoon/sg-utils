# Using threads (`ThreadSafeShotgun`)

A normal `shotgun_api3.Shotgun` connection is not thread-safe. If two threads use it at the same
time, requests can fail or return the wrong data.

{class}`~sg_tools.ThreadSafeShotgun` fixes this. It works just like `Shotgun`—same arguments and
same methods—so you can use it anywhere a `Shotgun` is expected:

```python
import os

from sg_tools import ThreadSafeShotgun

sg = ThreadSafeShotgun(
    os.environ["SG_URL"],
    script_name=os.environ["SG_SCRIPT_NAME"],
    api_key=os.environ["SG_API_KEY"],
)
```

## Running queries in parallel

Share one `ThreadSafeShotgun` across all your threads:

```python
from concurrent.futures import ThreadPoolExecutor


def shot_code(shot_id: int) -> str | None:
    shot = sg.find_one("Shot", [["id", "is", shot_id]], ["code"])
    return shot["code"] if shot else None


with ThreadPoolExecutor(max_workers=32) as pool:
    codes = list(pool.map(shot_code, range(1, 101)))
```

Behind the scenes, `ThreadSafeShotgun` runs each call on its own pool of worker threads. Each
worker gets its own connection, and they all share one login session.

By default, at most {data}`~sg_tools.DEFAULT_MAX_WORKERS` (10) requests run at the same time so
you don't overload the server. You can change this limit with `max_workers`:

```python
sg = ThreadSafeShotgun(url, script_name=name, api_key=key, max_workers=4)
```

## Expired sessions

If the login session expires, `ThreadSafeShotgun` automatically logs in again and retries the
failed call once.

If you passed an existing `session_token` directly instead of credentials, it cannot log in again
and will raise {class}`~shotgun_api3.AuthenticationFault`.

## Cleaning up

Use a `with` block so the worker threads shut down automatically when you're done:

```python
with ThreadSafeShotgun(url, script_name=name, api_key=key) as sg:
    projects = sg.find("Project", [], ["name"])
```

If you don't use `with`, call `sg.shutdown()` when finished. Calling any method after `shutdown()`
raises `RuntimeError`.
