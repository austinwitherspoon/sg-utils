# Quick start

Store your site URL and API credentials in environment variables rather than putting them directly
in your code:

- `SG_URL` — your site URL (for example `https://yourstudio.shotgrid.autodesk.com`)
- `SG_SCRIPT_NAME` — your API script name
- `SG_API_KEY` — your API script key

## Option 1: Using threads

If your code uses threads, use {class}`~sg_tools.ThreadSafeShotgun` instead of
`shotgun_api3.Shotgun`. It has the exact same methods, and you can share one instance across
threads:

```python
import os

from sg_tools import ThreadSafeShotgun

with ThreadSafeShotgun(
    os.environ["SG_URL"],
    script_name=os.environ["SG_SCRIPT_NAME"],
    api_key=os.environ["SG_API_KEY"],
) as sg:
    shots = sg.find("Shot", [], ["code"])
    print(len(shots))
```

See {doc}`thread_safe` for more details.

## Option 2: Using `asyncio`

If your code uses `async` and `await`, use {class}`~sg_tools.AsyncShotgun`:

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
        shots = await sg.find("Shot", [], ["code"])
        print(len(shots))


asyncio.run(main())
```

See {doc}`async_shotgun` for more details.
