<!-- ops-sync:begin — synced from portolan-sdi/portolan-ops. Edit there, not here. -->
# Portolan agent norms

All agents MUST read this document before starting work, with no exceptions, ever. (Claude Code does not read `AGENTS.md` but imports this file via a one-line `CLAUDE.md`.) Most of this content is synced downstream from `portolan-ops`. Put repo-specific instructions in `AGENTS.md`, never in `CLAUDE.md`, which the sync overwrites.

## Ground rules

Before you start work, read [norms/repos.md](https://github.com/portolan-sdi/portolan-ops/blob/main/norms/repos.md). Also read each norm the task touches: [norms/ci.md](https://github.com/portolan-sdi/portolan-ops/blob/main/norms/ci.md) for a workflow or CI change, [norms/prose.md](https://github.com/portolan-sdi/portolan-ops/blob/main/norms/prose.md) for prose you publish, and [norms/docs.md](https://github.com/portolan-sdi/portolan-ops/blob/main/norms/docs.md) for docs. The [policies](https://github.com/portolan-sdi/portolan-ops/blob/main/policies/) cover contribution, conduct, AI use, and security. Read the policy a task touches. Report a vulnerability as [SECURITY.md](https://github.com/portolan-sdi/portolan-ops/blob/main/policies/SECURITY.md) says.

The [portolan-spec](https://github.com/portolan-sdi/portolan-spec) repo is the absolute ground truth for the Portolan spec. All other tools are downstream of it.

Before documenting any command, flag, or API, verify that it exists.

Use conventional commits always.

All tickets and PRs MUST follow the [templates](https://github.com/portolan-sdi/portolan-ops/blob/main/templates/).

GitHub applies issue forms only in the web UI. With `gh issue create`, write each form field as a `### <field label>` heading, in the form's order. Include each field the selected form requires. When the form has a Priority field, give one of `P0` to `P3` from the [priority rubric](https://github.com/portolan-sdi/portolan-ops/blob/main/norms/repos.md#priority). Pass the form's type label with `--label`, and pass the body with `--body-file`.

## Org-wide facts

The canonical homepage is <https://www.portolan-sdi.org/>.

Community discussion happens in the [Portolan Google Group](https://groups.google.com/g/portolan) and the [Portolan channel](https://cloudnativegeo.slack.com/archives/C0A1JBH9529) in Cloud-Native Geo Slack. Planning happens in [org-level GitHub projects](https://github.com/orgs/portolan-sdi/projects/1).

Files between `ops-sync` markers are synced from [portolan-ops](https://github.com/portolan-sdi/portolan-ops). They are overwritten on every sync run. To change one, edit it in portolan-ops.

One canonical home per fact. If a value like a color, URL, or policy line exists in portolan-ops, link to it rather than copying it.
<!-- ops-sync:end -->

## This Repository

Builds and publishes the Portolan catalog
`portolan-mirrors/noaa-digital-coast-lidar`: NOAA Digital Coast coastal
lidar, linked in place as COPC in `s3://noaa-nos-coastal-lidar-pds/laz/`.
README.md explains the build, the sync and publishing.

### The publish boundary

`publish_dir` in `catalog.publish.yaml` (`work/build/catalog`, the build
output) is the published catalog. Everything in it is published, and nothing
outside it ever is. `catalog/` holds the tracked inputs that the build copies
into it: the root `catalog.json` and the thumbnails. Do not add a path
outside `publish_dir` to `tools/publish.py`.

### No point data, anywhere

Never copy a COPC, LAZ or LAS file into `work/build/catalog` or git. The
catalog links NOAA's files; the only point bytes this repository reads are
the first few KiB of each file (the header) and one whole sample tile per
dataset, streamed through sha256 and discarded. Never commit a GeoParquet or
PMTiles file either: the build generates them.

### Point clouds are COPC

Link only `.copc.laz` files whose header passes `tools/copc_header.py`
(LAS 1.4, point format 6 to 8, COPC info VLR first). A dataset without COPC
is listed in the root README as skipped, never linked as plain LAZ.

### The conformance allow-list

`ACCEPTED` in `tests/test_conformance.py` ships empty. Never add an entry
without a matching row in `docs/conformance.md` giving the rule, where it
fires, why it is accepted, and the issue tracking its removal.

### Published agent guides

`tools/docs.py` writes every README.md and AGENTS.md in the catalog. Every
claim in them is quoted from NOAA's files, measured from the build, or says
how the build makes a field. Each table of counts carries a claim check that
`tests/test_queries.py` runs. Upstream text goes through `docs.md()`.

### Contact

The only contact in the catalog, the docs and the providers is
nissim@radiant.earth.
