# Using `asyncio` (`AsyncShotgun`)

{class}`sg_tools.AsyncShotgun` is an `async` / `await` version of `shotgun_api3.Shotgun`.

It has the same methods, arguments, results, and exceptions as `Shotgun` (like
`shotgun_api3.Fault` and `shotgun_api3.AuthenticationFault`), so existing code is easy to convert.

## Connecting

Create an `AsyncShotgun` client just like `shotgun_api3.Shotgun` and `await` its methods:

```python
import asyncio
import os

from sg_tools import AsyncShotgun


async def main() -> None:
    sg = AsyncShotgun(
        os.environ["SG_URL"],
        script_name=os.environ["SG_SCRIPT_NAME"],
        api_key=os.environ["SG_API_KEY"],
    )
    shots = await sg.find("Shot", [["sg_status_list", "is", "ip"]], ["code"])
    print(len(shots))


asyncio.run(main())
```

All `shotgun_api3` login options work: `script_name` + `api_key`, `login` + `password` (with
optional `auth_token` for 2FA), `session_token`, and `sudo_as_login`.

## Running queries at the same time

Use {func}`asyncio.gather` to run multiple queries at once:

```python
sg = AsyncShotgun(url, script_name=name, api_key=key, max_concurrent_requests=5)
shots, assets, tasks = await asyncio.gather(
    sg.find("Shot", [], ["code"]),
    sg.find("Asset", [], ["code"]),
    sg.find("Task", [], ["content"]),
)
```

By default, at most 10 requests run at the same time so you don't overload the server. Change this
with `max_concurrent_requests`. Use each client from only one event loop.

## Uploading and downloading files

File uploads, thumbnails, and downloads work just like `shotgun_api3`, with `await`:

```python
await sg.upload("Version", version_id, "/path/to/movie.mov", field_name="sg_uploaded_movie")
await sg.upload_thumbnail("Asset", asset_id, "/path/to/thumb.png")
data = await sg.download_attachment(attachment)
```

## Using as a context manager

If you want the client to connect up front and close its HTTP connections when you're done, you
can opt in to using `async with`:

```python
async with AsyncShotgun(
    os.environ["SG_URL"],
    script_name=os.environ["SG_SCRIPT_NAME"],
    api_key=os.environ["SG_API_KEY"],
) as sg:
    shots = await sg.find("Shot", [], ["code"])
```

## Key differences from `shotgun_api3`

- **Use `await`:** Every method that talks to the server is `async` (including `close()`).
  Local-only helpers (`add_user_agent`, `reset_user_agent`, `set_session_uuid`, and
  `get_attachment_download_url`) stay regular functions.
- **Connects lazily:** Creating `AsyncShotgun(...)` does not talk to the server yet. It connects
  on your first query (or when you call `await sg.connect()`).
- **Extra options:** Pass `max_concurrent_requests` to limit parallel calls, or `transport` to
  plug in a custom `httpx2` transport (useful for tests).
- **Network errors:** Unrecovered network errors raise `httpx2` exceptions instead of `urllib`
  errors.
