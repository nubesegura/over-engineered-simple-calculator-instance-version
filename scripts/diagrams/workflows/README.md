# Workflow pipeline page generator

Sources of `docs/workflows-flow-animation.html`, the offline page that shows every GitHub Actions workflow of this
repository as release pipelines (jobs, steps and every scenario the YAML supports: pull requests, a pull request run
canceled by a newer commit, Dependabot pull requests, pushes, calls, governance, Python gate and docs failures, and the
custom rules scan and the security scan with their pass, block and error cases).

| File | What it holds |
|---|---|
| `data.json` | The single source of the page: workflow files (role, triggers), stages (one stage is one job, with its tasks; each task names the YAML steps it covers), and scenarios (trigger, stages, `after`, `outcome`, `failAt`, `skip`). |
| `engine.html` | The page engine (layout, playback, themes). Vendored as is; the data is injected, the engine is never edited by hand. |
| `build.py` | Checks the data against the real `.github/workflows/*.yml` and writes the page with the YAML line of every step. |

## Rebuild

From any folder, with PyYAML installed:

```bash
python scripts/diagrams/workflows/build.py          # writes docs/workflows-flow-animation.html
python scripts/diagrams/workflows/build.py --check  # exit 1 if the committed page differs from what the sources give
```

The output is deterministic. The build fails, and writes nothing, when a stage names a job or step that does not
exist, when a YAML step is not covered by any task, when a scenario is inconsistent, or when the data holds a
12-digit number or an e-mail address.

`--check` builds the page in memory and compares it byte for byte with `docs/workflows-flow-animation.html`. It
writes nothing; exit 0 means the committed page is exactly what the sources give.

The `docs` job of `.github/workflows/ci.yml` runs this check, and the `--check` of the two draw.io builders
(`scripts/diagrams/architect_layers.py`, `architect_components.py`), through `pytest scripts/tests`, after
`ruff check scripts` and `ruff format --check scripts`. Local run with the same pinned tools:

```bash
python -m pip install -r scripts/requirements-dev.txt
ruff check scripts && ruff format --check scripts
pytest scripts/tests
```

## When a workflow changes

1. Edit `data.json`: tasks and step names in execution order, and the scenarios. Read what the called scripts really
   do before writing a task description.
2. Set `asOf` to the date of the change.
3. Run the build, open the page in a browser and look at the changed scenarios, then commit the sources and the page
   together. A change that only moves YAML lines still changes the page (line numbers).

## When the pin of the custom rules scan changes

`.github/workflows/custom-rules-scan.yml` checks out the private rules repository at the commit in `RULES_COMMIT`
(tag in `RULES_DISPLAY`). The page does not read the rules repository, so a new pin only needs the text of
`data.json` updated: the tag and commit in the `meta` and tasks of stage `scan` and in the scenarios, and the controls
per environment if the new release changed them (see the rule catalog of the rules repository). Then set `asOf`,
rebuild and look at the custom rules scan scenarios.
