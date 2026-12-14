# Cached queries

Use {class}`~sg_tools.CachedFind` or {class}`~sg_tools.CachedFindOne` to define a query without
connecting to a site. Call `get(sg)` when you need its results:

```python
from sg_tools import CachedFind, CachedFindOne

EDITORIAL_GROUP = CachedFindOne("Group", [["name", "is", "Editorial"]], ["name"])
ACTIVE_PROJECTS = CachedFind("Project", [["sg_status", "is", "Active"]], ["name"], cache_ttl=60)

group = EDITORIAL_GROUP.get(sg)  # One entity, or None.
projects = ACTIVE_PROJECTS.get(sg)  # A list of entities.
```

By default, results (including empty results) remain cached for the lifetime of the query object.
Set `cache_ttl` to a non-negative number of seconds to expire them after each successful query;
zero always refreshes. Errors are not cached. Each query object has its own cache.

Entries are separated by site URL, script name, user login, and sudo login. Clients without a
known script or login, including session-token-only clients, are isolated by client instance.
This avoids sharing results between unknown identities; use the same client to reuse its cache.
Results and query arguments are copied to prevent accidental changes to cached data. A cache
synchronizes its own lookups, but a normal `Shotgun` connection still must not be shared across
threads; use `ThreadSafeShotgun` or separate connections instead.
