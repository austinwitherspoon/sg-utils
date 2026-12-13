# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `ThreadSafeShotgun`: a thread-safe `Shotgun` subclass that runs API calls on a worker thread
  pool (default 10 workers), giving each worker its own connection on a shared session.
- Project scaffolding: packaging, documentation, tests and contributor guidelines.
