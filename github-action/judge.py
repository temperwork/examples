"""The temperwork judge: the GitHub Action's run step (action.yml).

Runs a pipeline if asked (its document saved as the next version first), runs
the judge on its outputs or on the datasets given, waits for each run, then
reads GET /v1/executions/{judge run}/scores: the overall score and every
file's score of the judgement that run made. It writes them to a JSON file
(the output scores-file) and the job summary, and decides nothing about
them: the check step (check/action.yml) passes, fails or flags on them. It
fails the job only when a run fails or nothing could be judged.

Inputs come as INPUT_* environment variables (action.yml), the key as
TEMPERWORK_API_KEY. The standard library only: every GitHub runner has Python 3.
Any other CI makes the same calls (the Judge in CI guide shows them with curl).
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DONE = ('succeeded', 'failed', 'stopped', 'interrupted', 'partial')


class Failed(Exception):
    pass


class Api:
    """The few /v1 calls the judge step makes."""

    def __init__(self, key, url):
        self.key, self.url = key, url.rstrip('/')

    def call(self, method, path, body=None, idempotency_key=None):
        headers = {'Authorization': f'Bearer {self.key}', 'Accept': 'application/json'}
        data = None
        if method == 'POST':
            data, headers['Content-Type'] = json.dumps(body or {}).encode(), 'application/json'
        if idempotency_key:
            headers['Idempotency-Key'] = idempotency_key
        for attempt in range(4):
            try:
                req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(r.read() or b'{}')
            except urllib.error.HTTPError as e:
                try:
                    msg = (json.loads(e.read() or b'{}').get('error') or {}).get('message') or e.reason
                except ValueError:
                    msg = e.reason
                retry = e.code in (429, 503) and (method == 'GET' or idempotency_key) and attempt < 3
                if not retry:
                    raise Failed(f'{method} {path}: {e.code} {msg}') from None
                time.sleep(float(e.headers.get('Retry-After') or 2 ** attempt))
        raise Failed(f'{method} {path}: gave up')

    def wait(self, eid, timeout):
        """The execution once it has finished: each GET waits up to 25 seconds for it."""
        deadline = time.monotonic() + timeout
        while True:
            got = self.call('GET', f'/v1/executions/{urllib.parse.quote(eid)}?wait=25')
            if got.get('status') in DONE:
                return got
            if time.monotonic() > deadline:
                raise Failed(f'{eid} is still {got.get("status")} after {timeout // 60} minutes')


def inputs(env):
    def get(name, default=''):
        return (env.get('INPUT_' + name) or default).strip()

    return {'judge': get('JUDGE'), 'datasets': [d for d in re.split(r'[\s,]+', get('DATASETS')) if d],
            'pipeline': get('PIPELINE'), 'document': get('DOCUMENT'), 'input': get('INPUT'),
            'reference': get('REFERENCE'), 'timeout': int(float(get('TIMEOUT_MINUTES', '60')) * 60)}


def run_tag(env):
    """One per workflow run and attempt: the start of each Idempotency-Key and the output's name, so a
    re-run job never starts a run twice."""
    repo = re.sub(r'[^A-Za-z0-9_.-]', '-', env.get('GITHUB_REPOSITORY', 'local'))
    return f'gh-{repo}-{env.get("GITHUB_RUN_ID", "0")}-{env.get("GITHUB_RUN_ATTEMPT", "1")}'


def log(msg):
    print(msg, flush=True)


def save_document(api, pid, path):
    """The document as the pipeline's next version, unless its settings are the latest's: -> that version."""
    with open(path, encoding='utf-8') as f:
        doc = json.load(f)
    latest = api.call('GET', f'/v1/pipelines/{pid}')['latest_version']
    if api.call('GET', f'/v1/pipelines/{pid}/versions/{latest}/export').get('settings') == doc.get('settings'):
        log(f'{path}: the same settings as v{latest}')
        return latest
    v = api.call('POST', '/v1/pipelines/import', {'document': doc, 'pipeline_id': pid, 'base_version': latest})['version']
    log(f'{path}: saved as v{v}')
    return v


def finished(api, rec, what, timeout):
    log(f'{what}: {rec["execution_id"]}, waiting')
    done = api.wait(rec['execution_id'], timeout)
    if done.get('status') != 'succeeded':
        raise Failed(f'{what} {done["execution_id"]} ended {done.get("status")}: {done.get("error") or "no reason given"}')
    return done


def run_pipeline(api, a, tag):
    body = {'pipeline_id': a['pipeline'], 'data': {'input': a['input'], 'output': f'{a["input"]}-{tag}'[:120]}}
    if a['document']:
        body['version'] = save_document(api, a['pipeline'], a['document'])
    rec = api.call('POST', '/v1/executions', body, idempotency_key=f'{tag}-run')
    return list(finished(api, rec, f'pipeline run on {a["input"]}', a['timeout']).get('outputs') or [])


def judge(api, a, dataset, tag):
    data = {'input': dataset, **({'reference': a['reference']} if a['reference'] else {})}
    rec = api.call('POST', '/v1/executions', {'type': 'judge', 'pipeline_id': a['judge'], 'data': data},
                   idempotency_key=f'{tag}-judge-{dataset}')
    return finished(api, rec, f'judge run on {dataset}', a['timeout'])['execution_id']


def scores(api, eid, tries=5):
    """The scores of this judge run's judgement, every page of its files (409 while it is still being read
    back: asked again)."""
    path = f'/v1/executions/{urllib.parse.quote(eid)}/scores?limit=200'
    for n in range(tries):
        try:
            got = api.call('GET', path)
            break
        except Failed as e:
            if ': 409 ' not in str(e) or n == tries - 1:
                raise
            time.sleep(3)
    while got.get('next_cursor'):
        more = api.call('GET', f'{path}&cursor={urllib.parse.quote(got["next_cursor"])}')
        got = {**got, 'files': got['files'] + more['files'], 'next_cursor': more.get('next_cursor')}
    return got


def fmt(x):
    return '' if x is None else f'{x:.3f}' if isinstance(x, float) else str(x)


def summary(results, errors):
    lines = ['### temperwork judge', '', '| Dataset | Score | Steps | Files | Lowest files |', '|---|---|---|---|---|']
    for r in results:
        steps = ', '.join(f'{s.get("name")} {fmt(s.get("score"))}' for s in r.get('steps') or [])
        run = ((r.get('links') or {}).get('run') or {}).get('app')
        name = f'[{r["dataset"]}]({run})' if run else r['dataset']
        low = sorted(r.get('files') or [], key=lambda f: (f['score'], f['file']))[:3]
        lowest = ', '.join(f'{f["file"]} {fmt(f["score"])}' for f in low)
        lines.append(f'| {name} | {fmt(r.get("score"))} | {steps} | {fmt(r.get("files_count"))} | {lowest} |')
    return '\n'.join(lines + [f'- {e}' for e in errors]) + '\n'


def write(env, name, text):
    if env.get(name):
        with open(env[name], 'a', encoding='utf-8') as f:
            f.write(text)


def main(env=None, api=None):
    env = os.environ if env is None else env
    a = inputs(env)
    api = api or Api(env.get('TEMPERWORK_API_KEY', ''), env.get('TEMPERWORK_URL') or 'https://temperwork.com')
    tag = run_tag(env)
    results, errors = [], []
    try:
        if not a['judge']:
            raise Failed('judge: the judge\'s id')
        datasets = list(a['datasets'])
        if a['pipeline']:
            if not a['input']:
                raise Failed('input: the dataset the pipeline runs on')
            datasets += run_pipeline(api, a, tag)
        if not datasets:
            raise Failed('datasets: what to judge (or pipeline and input)')
        for d in datasets:
            r = {'dataset': d, **scores(api, judge(api, a, d, tag))}   # the scores name only the run
            results.append(r)
            log(f'{d}: score {fmt(r.get("score"))} over {r.get("files_count")} files')
    except Failed as e:
        errors.append(str(e))
        log(f'::error::{e}')
    path = os.path.join(env.get('RUNNER_TEMP') or '.', f'temperwork-scores-{tag}.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'datasets': results, 'errors': errors}, f, indent=1)
    last = results[-1] if results else {}
    write(env, 'GITHUB_OUTPUT', f'scores-file={path}\nscore={fmt(last.get("score"))}\n')
    write(env, 'GITHUB_STEP_SUMMARY', summary(results, errors))
    return 0 if results and not errors else 1


if __name__ == '__main__':
    sys.exit(main())
