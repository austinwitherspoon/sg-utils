# Quick start

Create a connection with the official client using an API script's credentials. Read them
from the environment rather than hard-coding them:

```python
import os

import shotgun_api3

sg = shotgun_api3.Shotgun(
    os.environ["SG_URL"],
    script_name=os.environ["SG_SCRIPT_NAME"],
    api_key=os.environ["SG_API_KEY"],
)
```

Check which version of `sg-tools` is installed:

```python
import sg_tools

print(sg_tools.__version__)
```

To share one connection between threads, see {doc}`thread_safe`.

For `asyncio` code, use {class}`sg_tools.AsyncShotgun`, which has the same API with
awaitable methods. See [Async client](async_shotgun.md).

Guides for each tool are added here as features land.
