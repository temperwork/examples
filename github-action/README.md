# temperwork judge gate (GitHub Action)

Fails a pull request when a temperwork judge's score drops: below a
minimum, or below what the pipeline's previous version scored.

```yaml
- uses: temperwork/examples/github-action@v1
  with:
    api-key: ${{ secrets.TEMPERWORK_API_KEY }}
    pipeline: pl-...
    document: pipeline.json
    input: holdout
    judge: pl-...
    min-score: '0.7'
```

Every input and output: [Judge in CI](https://temperwork.com/docs/judge-in-ci).
`gate.py` is the whole action: Python's standard library, no installs.
