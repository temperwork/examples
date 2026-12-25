# temperwork examples

Using [temperwork](https://temperwork.com) from your own tools.

| | |
|---|---|
| [`github-action/`](github-action) | Judge what a pull request makes, then fail or flag on the scores: `uses: temperwork/examples/github-action@v1` and `github-action/check@v1` |
| [`prompt-eval/`](prompt-eval) | A full working example: a prompt in the repository, evaluated by [a workflow](.github/workflows/prompt-eval.yml) on every pull request that changes it |
| [`ci/gate.sh`](ci/gate.sh) | The same check for any other CI (bash, curl, jq) |

How they work, every input and the API they call: [Judge in CI](https://temperwork.com/developers/judge-in-ci).
