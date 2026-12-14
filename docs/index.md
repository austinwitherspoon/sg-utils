```{image} sg-utils-social-preview.png
:alt: sg-utils social preview
:width: 100%
```

# sg-utils

Simple Python tools for **Autodesk Flow Production Tracking** (formerly ShotGrid / Shotgun).

`sg-utils` builds on the official `shotgun_api3` library so you can run many requests at once:

- {doc}`thread_safe` — share one connection safely across multiple threads.
- {doc}`async_shotgun` — use `async` / `await` with `asyncio`.
- {doc}`cache` — lazily cache common queries per site and identity.

```{toctree}
:maxdepth: 2

installation
quickstart
thread_safe
async_shotgun
cache
api
changelog
```
