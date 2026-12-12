# temperwork judge (GitHub Action)

Two steps. **judge** runs a pipeline (optionally saving a pipeline document
from the repository as its next version), runs a temperwork judge on what it
made, and reads the scores: the overall score and every file's. **check**
walks through those scores and fails the job on a low overall score or a low
file score, or only flags low files.

```yaml
- id: judge
  uses: temperwork/examples/github-action@v1
  with:
    api-key: ${{ secrets.TEMPERWORK_API_KEY }}
    pipeline: pl-...
    document: pipeline.json
    input: holdout
    judge: pl-...
- uses: temperwork/examples/github-action/check@v1
  with:
    scores: ${{ steps.judge.outputs.scores-file }}
    min-score: '0.7'        # fail when the overall score is below this
    min-file-score: '0.3'   # fail when any file is below this
    flag-file-score: '0.6'  # flag files below this, without failing
```

Every input and output: [Judge in CI](https://temperwork.com/docs/judge-in-ci).
`judge.py` and `check/check.py` are the whole action: Python's standard
library, no installs.
