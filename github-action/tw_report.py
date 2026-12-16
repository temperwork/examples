"""What the Action shows: the scores (and the change from a baseline, when the judge step compared one) as
Markdown for the job summary and a pull request comment, and that comment kept up to date.

One comment per judge on a pull request, found again by a hidden marker and edited in place on every push,
so the conversation holds the latest answer rather than one per run. The judge step writes it; the check
step puts its verdict in its own section of the same comment. The standard library only.
"""

import json
import urllib.error
import urllib.request

CHECK_START, CHECK_END = '<!-- temperwork-check -->', '<!-- /temperwork-check -->'
MINUS = '−'


def marker(judge_id):
    return f'<!-- temperwork-judge {judge_id or ""} -->'


def num(x):
    return '' if x is None else f'{x:.2f}'


def signed(x):
    if x is None:
        return ''
    if round(x, 2) == 0:
        return '0.00'
    return f'+{x:.2f}' if x > 0 else f'{MINUS}{-x:.2f}'


def cell(text, at_most=180):
    """Text fit for one table cell: no pipes or line breaks, at most so long."""
    t = ' '.join(str(text or '').split()).replace('|', '\\|')
    return t if len(t) <= at_most else t[:at_most - 1].rstrip() + '…'


def link(text, url):
    return f'[{text}]({url})' if url else text


VERDICT = {'better': 'better', 'worse': 'worse', 'luck': 'could be luck', 'same': 'no change'}


def verdict_line(b):
    """One sentence on the change from the baseline: the mean change per file and its 95% range."""
    d = b.get('diff')
    if not d:
        return f'no files in common with {b["label"]}'
    word = VERDICT[b['verdict']]
    words = {'better': f'**better** than {b["label"]}', 'worse': f'**worse** than {b["label"]}',
             'luck': f'**could be luck** against {b["label"]}', 'same': f'**no change** from {b["label"]}'}.get(b['verdict'], word)
    return (f'{words}: {signed(d["diff"])} a file on average (95% range {signed(d["lo"])} to {signed(d["hi"])}, '
            f'{b["files_compared"]} files; {b["better"]} up, {b["worse"]} down)')


def dataset_md(r, show):
    run = ((r.get('links') or {}).get('run') or {}).get('app')
    b = r.get('baseline')
    lines = [f'#### {link(r["dataset"], run)}', '']
    head = f'Score **{num(r.get("score"))}** over {r.get("files_count")} files'
    if b and b.get('score') is not None:
        head += f' ({link(b["label"], b.get("link"))}: {num(b["score"])}, {signed(b.get("change"))})'
    lines.append(head)
    if b:
        lines += ['', verdict_line(b)]
        for n in b.get('notes') or []:
            lines.append(f'> {n}')
    steps = r.get('steps') or []
    if steps:
        was = {s['step']: s.get('was') for s in (b or {}).get('steps') or []}
        lines += ['']
        if b:
            lines += ['| Judge step | Score | Baseline | Change |', '|---|---|---|---|']
            lines += [f'| {cell(s.get("name"))} | {num(s.get("score"))} | {num(was.get(s["step"]))} | '
                      f'{signed(None if was.get(s["step"]) is None or s.get("score") is None else s["score"] - was[s["step"]])} |'
                      for s in steps]
        else:
            lines += ['| Judge step | Score | Passed |', '|---|---|---|']
            lines += [f'| {cell(s.get("name"))} | {num(s.get("score"))} | {s.get("passed", "")} of {s.get("total", "")} |'
                      for s in steps]
    drops = [f for f in (b or {}).get('drops') or [] if f['change'] < 0][:show]
    if drops:
        lines += ['', '<details open><summary>Biggest drops</summary>', '',
                  '| File | Score | Was | Change | Why |', '|---|---|---|---|---|']
        lines += [f'| {cell(f["file"], 80)} | {num(f["score"])} | {num(f["was"])} | {signed(f["change"])} | {cell(f.get("reason"))} |'
                  for f in drops]
        lines += ['', '</details>']
    low = sorted(r.get('files') or [], key=lambda f: (f['score'], f['file']))[:show]
    if low:
        lines += ['', '<details><summary>Lowest files</summary>', '', '| File | Score | Why |', '|---|---|---|']
        lines += [f'| {cell(f["file"], 80)} | {num(f["score"])} | {cell(f.get("reason"))} |' for f in low]
        lines += ['', '</details>']
    return lines


def render(data, show=5):
    """The judge step's Markdown: a heading with the judge, then each dataset judged."""
    j = data.get('judge') or {}
    name = j.get('name') or j.get('id') or 'judge'
    title = f'### temperwork: {cell(name, 80)}' + (f' (v{j["version"]})' if j.get('version') else '')
    lines = [title, '']
    for r in data.get('datasets') or []:
        lines += dataset_md(r, show) + ['']
    lines += [f'- {e}' for e in data.get('errors') or []]
    return '\n'.join(lines).rstrip() + '\n'


# --- the pull request comment ---

def pull_number(env):
    """The pull request this workflow runs for, from the event GitHub wrote: None outside a pull request."""
    path = env.get('GITHUB_EVENT_PATH')
    if not path:
        return None
    try:
        with open(path, encoding='utf-8') as f:
            ev = json.load(f)
    except (OSError, ValueError):
        return None
    pr = ev.get('pull_request') or {}
    return pr.get('number') or ((ev.get('issue') or {}).get('pull_request') and ev['issue'].get('number')) or None


def github(env, token, method, path, body=None):
    url = (env.get('GITHUB_API_URL') or 'https://api.github.com').rstrip('/') + path
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
                                          'Content-Type': 'application/json', 'X-GitHub-Api-Version': '2022-11-28'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b'null')


def upsert_comment(env, token, mark, make):
    """Edit the pull request's comment that carries mark, or add one: make(old body or None) -> the new body.
    -> a line for the log: what was done, or why nothing was (never raises: a comment is never worth failing a build)."""
    number = pull_number(env)
    if not number:
        return 'no pull request: no comment'
    if not token:
        return 'no github-token: no comment'
    repo = env.get('GITHUB_REPOSITORY', '')
    try:
        found = None
        for page in range(1, 11):
            got = github(env, token, 'GET', f'/repos/{repo}/issues/{number}/comments?per_page=100&page={page}')
            found = next((c for c in got if mark in (c.get('body') or '')), None)
            if found or len(got) < 100:
                break
        body = make(found['body'] if found else None)
        if found:
            github(env, token, 'PATCH', f'/repos/{repo}/issues/comments/{found["id"]}', {'body': body})
            return f'updated the comment on pull request #{number}'
        github(env, token, 'POST', f'/repos/{repo}/issues/{number}/comments', {'body': body})
        return f'commented on pull request #{number}'
    except urllib.error.HTTPError as e:
        hint = ' (give the job "permissions: pull-requests: write")' if e.code in (401, 403, 404) else ''
        return f'::warning title=temperwork::no comment on pull request #{number}: {e.code} {e.reason}{hint}'
    except (urllib.error.URLError, OSError, ValueError) as e:
        return f'::warning title=temperwork::no comment on pull request #{number}: {e}'


def with_check(old, mark, section):
    """old (the judge step's comment, or None) with the check's section put in, or replaced."""
    block = f'{CHECK_START}\n{section.rstrip()}\n{CHECK_END}'
    if not old:
        return f'{mark}\n{block}\n'
    if CHECK_START in old and CHECK_END in old:
        head, rest = old.split(CHECK_START, 1)
        return head + block + rest.split(CHECK_END, 1)[1]
    first, _, rest = old.partition('\n')   # the marker's line, then the judge's Markdown
    return f'{first}\n{block}\n\n{rest}'


def env_flag(env, name, default):
    v = (env.get('INPUT_' + name) or default).strip().lower()
    return v in ('true', 'yes', '1', 'on')
