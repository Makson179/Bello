"""Live run map for Bello runs: a local, read-only web page (``bello ui``).

* :mod:`supervisor.ui.safe_files` – allowlisted, bounded, link-free reads;
* :mod:`supervisor.ui.tailers` – polling followers for atomically replaced files;
* :mod:`supervisor.ui.sources` – live and replay readers producing raw records;
* :mod:`supervisor.ui.normalize` – raw records to UI events, version 1;
* :mod:`supervisor.ui.mapbuilder` – UI events to the map model and its operations;
* :mod:`supervisor.ui.labels` – every title on the map, by fixed rules;
* :mod:`supervisor.ui.server` / :mod:`supervisor.ui.security` – loopback HTTP + SSE;
* :mod:`supervisor.ui.cli` – the ``bello ui`` command and the map started with each run.
"""
