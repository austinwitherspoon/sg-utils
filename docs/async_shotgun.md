# Async client

{class}`sg_tools.AsyncShotgun` is an `asyncio` version of `shotgun_api3.Shotgun`. It has the
same methods, arguments, results, and exceptions, but every network call is `async` and uses
[httpx2](https://github.com/pydantic/httpx2) so it never blocks the event loop.

It reuses `shotgun_api3`'s exceptions (`shotgun_api3.Fault`, `shotgun_api3.AuthenticationFault`,
`shotgun_api3.ShotgunError`, and so on), time zones, and filter syntax, so existing code is easy
to port:

```python
import shotgun_api3

from sg_tools import AsyncShotgun

try:
    await sg.find_one("Shot", [["id", "is", 1]])
except shotgun_api3.Fault as error:
    ...
```

`AsyncShotgun` can be imported from `sg_tools` or `sg_tools.async_shotgun`. Its settings class,
{class}`~sg_tools.async_shotgun.AsyncShotgunConfig`, is in `sg_tools.async_shotgun`.

## Connecting

Use `async with` so the client connects on entry and closes its connections when done:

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

If you don't use `async with`, await {meth}`~sg_tools.AsyncShotgun.connect` (or just start making
calls) and await {meth}`~sg_tools.AsyncShotgun.close` when finished.

All `shotgun_api3` login methods are supported: script name + API key, login + password (with
optional `auth_token` for 2FA), `session_token`, and `sudo_as_login`.

## Running calls at the same time

You can share one `AsyncShotgun` across many async tasks with {func}`asyncio.gather`. At most
`max_concurrent_requests` (10 by default) run at once so you don't overwhelm the site:

```python
async with AsyncShotgun(url, script_name=name, api_key=key, max_concurrent_requests=5) as sg:
    shots, assets, tasks = await asyncio.gather(
        sg.find("Shot", [], ["code"]),
        sg.find("Asset", [], ["code"]),
        sg.find("Task", [], ["content"]),
    )
```

Use each client from one event loop only.

## Files

Uploads, thumbnails, and downloads work just like `shotgun_api3`, including direct and multipart
uploads to S3. File reading and writing run in background threads so they don't block the event
loop:

```python
await sg.upload("Version", version_id, "/path/to/movie.mov", field_name="sg_uploaded_movie")
await sg.upload_thumbnail("Asset", asset_id, "/path/to/thumb.png")
data = await sg.download_attachment(attachment)
```

## Differences from `shotgun_api3`

- **Async methods.** Every method that talks to the server must be awaited, including `close()`.
  Local-only methods (`add_user_agent`, `reset_user_agent`, `set_session_uuid`, and
  `get_attachment_download_url`) stay synchronous.
- **No network calls in `__init__`.** The server is contacted on `async with`, `connect()`, or
  the first API call. Reading `server_info` or `server_caps` before connecting raises
  `ShotgunError`.
- **Explicit thumbnail options.** `upload_thumbnail` and `upload_filmstrip_thumbnail` accept
  keyword-only `display_name`, `tag_list`, and `created_at` instead of `**kwargs`.
- **Extra keyword-only options.** `max_concurrent_requests` limits concurrent calls, and
  `transport` accepts a custom `httpx2.AsyncBaseTransport` (such as `httpx2.MockTransport` for
  tests).
- **Certificates.** If `ca_certs` and `SHOTGUN_API_CACERTS` are not set, the system's default
  certificates are used.
- **No stored cookies.** Server responses do not store cookies on the client.
- **Network errors.** Unrecovered network errors raise `httpx2` exceptions (such as
  `httpx2.TransportError`) instead of `urllib`/`httplib2` errors.
