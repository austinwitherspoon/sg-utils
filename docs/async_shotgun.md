# Using `asyncio` (`AsyncShotgun`)

{class}`sg_tools.AsyncShotgun` is an `async` / `await` version of `shotgun_api3.Shotgun`.

It has the same methods, arguments, results, and exceptions as `Shotgun` (like
`shotgun_api3.Fault` and `shotgun_api3.AuthenticationFault`), so existing code is easy to convert.

## Connecting

Use `async with` so the client connects automatically and closes cleanly when done:

```python
import asyncio
import os

from sg_tools import AsyncShotgun


async def main() -> None:
    async with AsyncShotgun(
        os.environ["SG_URL"],
        script_name=os.environ["SG_SCRIPT_NAME"],
        api_key=os.environ["SG_API_KEY"],
    ) as sg:
        shots = await sg.find("Shot", [["sg_status_list", "is", "ip"]], ["code"])
        print(len(shots))


asyncio.run(main())
```

If you don't use `async with`, call `await sg.connect()` (or just start making calls) and
`await sg.close()` when finished.

All `shotgun_api3` login options work: `script_name` + `api_key`, `login` + `password` (with
optional `auth_token` for 2FA), `session_token`, and `sudo_as_login`.

## Running queries at the same time

Use {func}`asyncio.gather` to run multiple queries at once:

```python
async with AsyncShotgun(url, script_name=name, api_key=key, max_concurrent_requests=5) as sg:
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

## Key differences from `shotgun_api3`

- **Use `await`:** Every method that talks to the server is `async` (including `close()`).
  Local-only helpers (`add_user_agent`, `reset_user_agent`, `set_session_uuid`, and
  `get_attachment_download_url`) stay regular functions.
- **Connects lazily:** Creating `AsyncShotgun(...)` does not talk to the server yet. It connects
  when you enter `async with`, call `await sg.connect()`, or make your first query.
- **Extra options:** Pass `max_concurrent_requests` to limit parallel calls, or `transport` to
  plug in a custom `httpx2` transport (useful for tests).
- **Network errors:** Unrecovered network errors raise `httpx2` exceptions instead of `urllib`
  errors.
