# Evaluate a prompt on every pull request

A support bot's prompt lives in [`prompt.md`](prompt.md). When a pull request
changes it, [a workflow](../.github/workflows/prompt-eval.yml) passes the new
prompt to the [temperwork action](../github-action), which answers twelve
customer questions with it, judges the answers and returns the scores. The
build passes or fails on them, and the pull request gets a comment with the
scores against the prompt on main.

```
prompt.md ──> temperwork action ──> scores ──> check: pass or fail
              answers questions/                PR comment
              judges the answers
```

| File | |
|---|---|
| [`prompt.md`](prompt.md) | the prompt being tested |
| [`questions/`](questions) | what customers ask, one file each |
| [`pipeline.json`](pipeline.json) | the model that answers, and its settings |
| [`judge.json`](judge.json) | what a good answer is: three automated checks (no card numbers, no leaked instructions, short), then a model checks that it stays the assistant, stays on topic, follows the policy and answers the customer |
| [`setup.py`](setup.py) | puts the questions, pipeline and judge in your temperwork the first time |
| [`prompt-eval.yml`](../.github/workflows/prompt-eval.yml) | the workflow |

## Try it in your own repository

1. Copy `prompt-eval/` and `.github/workflows/prompt-eval.yml`.
2. On [temperwork.com](https://temperwork.com), Account, API keys: make a key
   with **Read and write**. Save it as the repository secret
   `TEMPERWORK_API_KEY`.
3. Push to main. That run makes everything in temperwork and keeps this
   prompt as the one to compare with.
4. Change `prompt.md` in a pull request and read the comment. Or type a prompt
   in Actions > Prompt eval > Run workflow.

A run costs about 8 credits, and needs 30 free: each run holds 30 until it
is done.

Pull requests from forks are skipped: GitHub gives them no secrets.

## Make it yours

Replace the questions with real ones, and the policy in `judge.json` with what
your answers must follow. The thresholds are in the workflow's last step.
Every input: [Judge in CI](https://temperwork.com/developers/judge-in-ci).
