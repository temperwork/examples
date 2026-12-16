"""The temperwork check: the GitHub Action's check step (check/action.yml).

Reads the scores file the judge step wrote (its output scores-file) and walks
through every dataset and file in it:

- min-score: the job fails when a dataset's overall score is below it;
- min-file-score: the job fails when any file's score is below it;
- flag-file-score: a file below it is flagged (a warning on the run and a
  line in the job summary), and the job doesn't fail for it;
- max-drop: the job fails when a dataset's overall score is below the
  baseline's (the judge step's baseline input) by more than it;
- fail-if-worse: the job fails when a dataset is worse than the baseline
  beyond luck (the whole 95% range of the mean change a file below zero).

Any threshold left empty isn't checked. It calls no temperwork API: the
scores came from the judge step. On a pull request it puts its verdict in the
judge step's comment (comment: false leaves it out). The standard library only.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tw_report  # noqa: E402


class Bad(Exception):
    pass


def number(env, name):
    v = (env.get('INPUT_' + name) or '').strip()
    if not v:
        return None
    try:
        x = float(v)
    except ValueError:
        raise Bad(f'{name.lower().replace("_", "-")}: a number from 0 to 1, not {v!r}') from None
    if not 0 <= x <= 1:
        raise Bad(f'{name.lower().replace("_", "-")}: a number from 0 to 1, not {v}')
    return x


def fmt(x):
    return '' if x is None else f'{x:.3f}' if isinstance(x, float) else str(x)


def check(data, min_score=None, min_file_score=None, flag_file_score=None, max_drop=None, fail_if_worse=False):
    """-> (failures, flags): failures fail the job; flags only mark files."""
    failures, flags = list(data.get('errors') or []), []
    if not data.get('datasets'):
        failures.append('no scores to check: the judge step judged nothing')
    for d in data.get('datasets') or []:
        name, score = d.get('dataset'), d.get('score')
        if min_score is not None and (score is None or score < min_score):
            failures.append(f'{name}: overall score {fmt(score) or "none"} is below {fmt(min_score)}')
        b = d.get('baseline') or {}
        if (max_drop is not None or fail_if_worse) and b.get('score') is None:
            flags.append(f'{name}: no baseline to compare with' + (f' ({b["label"]})' if b.get('label') else ''))
        if max_drop is not None and b.get('change') is not None and -b['change'] > max_drop + 1e-9:
            failures.append(f'{name}: overall score fell {fmt(-b["change"])} from {b["label"]}, more than {fmt(max_drop)}')
        if fail_if_worse and b.get('verdict') == 'worse':
            dd = b['diff']
            failures.append(f'{name}: worse than {b["label"]} beyond luck ({fmt(dd["diff"])} a file, 95% range '
                            f'{fmt(dd["lo"])} to {fmt(dd["hi"])})')
        for f in d.get('files') or []:
            where = f'{name}/{f["file"]}'
            if min_file_score is not None and f['score'] < min_file_score:
                failures.append(f'{where}: score {fmt(f["score"])} is below {fmt(min_file_score)}')
            elif flag_file_score is not None and f['score'] < flag_file_score:
                flags.append(f'{where}: score {fmt(f["score"])} is below {fmt(flag_file_score)}')
    return failures, flags


def summary(failures, flags, bars):
    shown = [f'{k} {fmt(v)}' if not isinstance(v, bool) else k for k, v in bars if v not in (None, False)]
    lines = ['### temperwork check', '', ', '.join(shown) or 'no thresholds', '']
    lines.append(f'**{"failed" if failures else "passed"}**: {len(failures)} failure(s), {len(flags)} flagged')
    if failures:
        lines += ['', '#### Failures'] + [f'- {x}' for x in failures]
    if flags:
        lines += ['', '#### Flagged'] + [f'- {x}' for x in flags]
    return '\n'.join(lines) + '\n'


def write(env, name, text):
    if env.get(name):
        with open(env[name], 'a', encoding='utf-8') as f:
            f.write(text)


def main(env=None):
    env = os.environ if env is None else env
    try:
        bars = [('min-score', number(env, 'MIN_SCORE')), ('min-file-score', number(env, 'MIN_FILE_SCORE')),
                ('flag-file-score', number(env, 'FLAG_FILE_SCORE')), ('max-drop', number(env, 'MAX_DROP')),
                ('fail-if-worse', tw_report.env_flag(env, 'FAIL_IF_WORSE', 'false'))]
        path = (env.get('INPUT_SCORES') or '').strip()
        if not path:
            raise Bad('scores: the judge step\'s scores-file output')
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (Bad, OSError, ValueError) as e:
        print(f'::error title=temperwork check::{e}', flush=True)
        write(env, 'GITHUB_OUTPUT', 'passed=false\nfailed=0\nflagged=0\n')
        return 1
    failures, flags = check(data, *(v for _, v in bars))
    for x in failures:
        print(f'::error title=temperwork check::{x}', flush=True)
    for x in flags:
        print(f'::warning title=temperwork check::{x}', flush=True)
    write(env, 'GITHUB_OUTPUT', f'passed={str(not failures).lower()}\nfailed={len(failures)}\nflagged={len(flags)}\n')
    md = summary(failures, flags, bars)
    write(env, 'GITHUB_STEP_SUMMARY', md)
    if tw_report.env_flag(env, 'COMMENT', 'true'):
        mark = tw_report.marker((data.get('judge') or {}).get('id'))
        section = md.replace('### temperwork check', '#### Check: ' + ('failed' if failures else 'passed'), 1)
        print(tw_report.upsert_comment(env, (env.get('INPUT_GITHUB_TOKEN') or '').strip(), mark,
                                       lambda old: tw_report.with_check(old, mark, section)), flush=True)
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
