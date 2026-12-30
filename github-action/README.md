# temperwork judge (GitHub Action)

Two steps. **judge** checks everything first (pipeline, input, models, the
judge's keys, credits), runs a pipeline (or a pipeline document from the
repository, unsaved), runs a temperwork judge on what it made, and reads the
scores: the overall score and every file's. Optionally it
compares them with what you shipped (`baseline: in-use`, the pipeline's
version in use) and writes one comment on the pull request. **check** walks
through those scores and fails the job on a low overall score, a low file
score or a drop from the baseline, or only flags low files.

```yaml
- id: judge
  uses: temperwork/examples/github-action@v1
  with:
    api-key: ${{ secrets.TEMPERWORK_API_KEY }}
    pipeline: pl-...
    document: pipeline.json
    input: holdout
    judge: pl-...
    baseline: in-use                                        # compare with the version in use
    set-in-use: ${{ github.event_name == 'push' }}          # pushes to main save it and set it
    seed: '1234'                                            # the same randomness as the baseline
- uses: temperwork/examples/github-action/check@v1
  with:
    scores: ${{ steps.judge.outputs.scores-file }}
    min-score: '0.7'        # fail when the overall score is below this
    min-file-score: '0.3'   # fail when any file is below this
    flag-file-score: '0.6'  # flag files below this, without failing
    max-drop: '0.05'        # fail when the overall score fell more than this from the baseline
    fail-if-worse: 'true'   # fail when it is worse than the baseline beyond luck
```

Several judges on one pull request: one judge step and one check step each,
in one job or several. Steps that ask for the same pipeline run share it, so it
runs once, and each judge has its own comment. Put `set-in-use` on the last
judge only, or the later ones compare the new version with itself.

Pull requests need only a key with the **run** scope (Account, API keys:
read and run); `set-in-use` saves a version, so it needs **write**. The
comment needs `permissions: pull-requests: write` on the job (`comment:
'false'` on both steps for none).

Every input and output: [Judge in CI](https://temperwork.com/developers/judge-in-ci).
`judge.py`, `check/check.py` and `tw_report.py` (the comment) are the whole
action: Python's standard library, no installs.
