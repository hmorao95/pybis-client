# CLAUDE.md

This project's agent instructions live in [AGENTS.md](AGENTS.md). Read and follow
them.

@AGENTS.md

Key reminders for this repo:

- Run the full quality gate before committing (see AGENTS.md).
- Branch, open a PR, squash-merge when CI is green.
- Commit as the repository owner.
- The BIS publishes no request rate and reserves the right to limit IP
  access; the client sends one request a second per host (`BIS_LIMIT`, keys
  `stats.bis.org` and `data.bis.org`) and every request goes through a
  throttle. Keep live exploration to a handful of requests; the test suite
  never touches the network.
- Never cache answers on disk. Bulk files go to memory or the caller's path.
- With labels, SDMX-CSV 2.0 has label columns only after coded components;
  attribute-only rows are spread over the observations (see AGENTS.md).
- Releases bump the version in `pyproject.toml`, `CITATION.cff`, the README
  citation and `uv.lock` together; publishing a GitHub release uploads to
  PyPI (`publish.yml`).
- Citation and data terms: keep `CITATION.cff`, the README citation and the README
  "Data and terms" section up to date; commit or ship nothing that the BIS's terms forbid redistributing.
