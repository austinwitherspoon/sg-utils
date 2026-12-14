# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `CachedFind` and `CachedFindOne` lazily cache queries per site and authentication identity,
  optionally expiring results after a configurable time.
- `ThreadSafeShotgun`: a thread-safe `Shotgun` subclass that runs API calls on a worker thread
  pool (default 10 workers), giving each worker its own connection on a shared session.
- Project scaffolding: packaging, documentation, tests and contributor guidelines.
- `AsyncShotgun` (in `sg_tools.async_shotgun`, also exported from `sg_tools`): an `asyncio`
  version of `shotgun_api3.Shotgun` built on `httpx2`, with a configurable limit on concurrent
  requests.
