# sg-tools

Simple Python tools for **Autodesk Flow Production Tracking** (formerly ShotGrid / Shotgun).

`sg-tools` builds on the official `shotgun_api3` library so you can run many requests at once:

- {doc}`thread_safe` — share one connection safely across multiple threads.
- {doc}`async_shotgun` — use `async` / `await` with `asyncio`.

```{toctree}
:maxdepth: 2

installation
quickstart
thread_safe
async_shotgun
api
changelog
```
