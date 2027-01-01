"""The temperwork judge: the GitHub Action's run step (action.yml).

Runs a pipeline if asked (its document saved as the next version first), runs
the judge on its outputs or on the datasets given, waits for each run, then
reads GET /v1/executions/{judge run}/scores: the overall score and every
file's score of the judgement that run made, and the judge's reasons for the
lowest files.

With a baseline (the pipeline's version in use, a version, or a judge run), it
also finds that version's latest judged run on the same input (or runs it,
with baseline-missing: run) and compares file by file: the change in the
overall score and each judge step's, the mean change a file with a 95% range
(a paired bootstrap over files, as the studio's Compare does), and the files
that dropped most.

A dataset (or the reference) can be a folder in the bucket of an environment of
your own, s3://bucket/folder/: it lists the folder with the job's own AWS access
(the aws command), sends temperwork the file names, never the files, and judges
it there.

It writes all of it to a JSON file (the output scores-file), the job summary
and, on a pull request, one comment it edits on every push. It decides
nothing: the check step (check/action.yml) passes, fails or flags on them. It
fails the job only when a run fails or nothing could be judged.

Inputs come as INPUT_* environment variables (action.yml), the key as
TEMPERWORK_API_KEY. The standard library only: every GitHub runner has Python 3.
Any other CI makes the same calls (the Judge in CI guide shows them with curl).
"""

import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tw_report  # noqa: E402

DONE = ('succeeded', 'failed', 'stopped', 'interrupted', 'partial')


class Failed(Exception):
    def __init__(self, msg, status=None, body=None):
        super().__init__(msg)
        self.status, self.body = status, body or {}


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
                    got = json.loads(e.read() or b'{}')
                    msg = (got.get('error') or {}).get('message') or e.reason
                except ValueError:
                    got, msg = {}, e.reason
                # A 409 'still being answered': another job of this workflow run is starting the same run.
                again = e.code in (429, 503) or (e.code == 409 and 'still being answered' in msg)
                retry = again and (method == 'GET' or idempotency_key) and attempt < 3
                if not retry:
                    raise Failed(f'{method} {path}: {e.code} {msg}', e.code, got) from None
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

    missing = get('BASELINE_MISSING', 'skip').lower()
    if missing not in ('skip', 'run'):
        raise Failed(f'baseline-missing: skip or run, not {missing!r}')
    try:
        show = max(0, min(int(get('DETAILS', '5')), 50))
    except ValueError:
        raise Failed('details: a whole number of files') from None
    seed = get('SEED')
    if seed and not (seed.isdigit() and int(seed) < 2 ** 32):
        raise Failed(f'seed: a whole number from 0 to {2 ** 32 - 1}, not {seed!r}')
    return {'judge': get('JUDGE'), 'datasets': [d for d in re.split(r'[\s,]+', get('DATASETS')) if d],
            'pipeline': get('PIPELINE'), 'document': get('DOCUMENT'), 'input': get('INPUT'),
            'reference': get('REFERENCE'), 'timeout': int(float(get('TIMEOUT_MINUTES', '60')) * 60),
            'baseline': get('BASELINE'), 'baseline_missing': missing,
            'set_in_use': tw_report.env_flag(env, 'SET_IN_USE', 'false'),
            'comment': tw_report.env_flag(env, 'COMMENT', 'true'), 'token': get('GITHUB_TOKEN'), 'details': show,
            'environment': get('ENVIRONMENT'), 'seed': int(seed) if seed else None, 'validate': tw_report.env_flag(env, 'VALIDATE', 'true')}


def run_tag(env):
    """One per workflow run and attempt: the start of each Idempotency-Key and the output's name. A digest
    of the request follows it (digest), so several judges in one workflow run each start their own judge run,
    and share the pipeline's when they ask for the same one."""
    repo = re.sub(r'[^A-Za-z0-9_.-]', '-', env.get('GITHUB_REPOSITORY', 'local'))
    return f'gh-{repo}-{env.get("GITHUB_RUN_ID", "0")}-{env.get("GITHUB_RUN_ATTEMPT", "1")}'


def digest(what):
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()[:8]


def log(msg):
    print(msg, flush=True)


def q(path, **params):
    return f'{path}?{urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})}'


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


def read_document(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def run_body(a, tag, suffix='', **settings):
    """The pipeline run's body, as validated and as started; settings: the version or the document it runs.
    The output's name ends in the request's digest: two pipelines on one input never share an output."""
    body = {'pipeline_id': a['pipeline'], **settings}
    if a['seed'] is not None:
        body['run'] = {'seed': a['seed']}
    name = f'{a["input"]}-{tag}{suffix}'
    return {**body, 'data': {'input': a['input'], 'output': f'{name[:81]}-{digest([name, body])}'}}


def validate(api, a, tag):
    """Every check the runs would make, before any starts (POST /v1/executions/validate): the pipeline (or its
    document), its input, models, keys and credits, and the judge on what it will make. Fails with every
    problem at once, so nothing is run and paid for only for the judge to be refused."""
    settings = {'document': read_document(a['document'])} if a['document'] else {}
    body = {**run_body(a, tag, **settings), 'judges': [{'judge_id': a['judge'], **({'reference': a['reference']} if a['reference'] else {})}]}
    try:
        got = api.call('POST', '/v1/executions/validate', body)
    except Failed as e:   # 412 not_enabled, 402, 404 or 400: every problem in the error
        err = e.body.get('error') or {}
        if not err.get('problems'):
            raise
        for p in err['problems']:
            where = ' '.join(x for x in (p.get('type'), p.get('id'), f'step "{p["step"]}"' if p.get('step') else '') if x)
            log(f'::error title=temperwork validate ({p.get("code")})::{where}: {p.get("message")}')
        raise Failed(f'validation: {e.status} {err.get("code")}: '
                     + ' '.join(f'[{p.get("type")} {p.get("id") or ""}{" / " + p["step"] if p.get("step") else ""}] '
                                f'{p.get("message")}' for p in err['problems'])) from None
    for w in got.get('warnings') or []:
        log(f'::warning title=temperwork judge::{w}')
    log(f'validated: makes {", ".join(got.get("outputs") or [])}'
        + (f', about {got["credits"]["credits"]} credits' if (got.get('credits') or {}).get('credits') is not None else ''))
    return got


def run_pipeline(api, a, tag, version=None, suffix='', key='run'):
    """-> the finished run: its execution_id, version, outputs and whether it ran the document unsaved."""
    settings, unsaved = {}, False
    if version is not None:
        settings['version'] = version
    elif a['document'] and a['set_in_use']:   # what main ships: saved as the next version, made the one in use after
        settings['version'] = save_document(api, a['pipeline'], a['document'])
    elif a['document']:   # a pull request's: run as it is, no version saved
        settings['document'], unsaved = read_document(a['document']), True
    body = run_body(a, tag, suffix, **settings)
    rec = api.call('POST', '/v1/executions', body, idempotency_key=f'{tag}-{key}-{digest(body)}')
    done = finished(api, rec, f'pipeline run on {a["input"]}', a['timeout'])
    return {**done, 'version': done.get('version', body.get('version')), 'outputs': list(done.get('outputs') or []),
            'unsaved': unsaved}


def is_folder(name):
    return name.startswith('s3://')


def s3_names(location, run=subprocess.run):
    """The names of the files directly in an S3 folder, listed with the job's own AWS access. Empty files are
    left out, as the judge worker leaves them."""
    bucket, _, prefix = location[len('s3://'):].partition('/')
    prefix = prefix.strip('/') + '/'
    if not bucket or prefix == '/':
        raise Failed(f'{location}: a folder is s3://bucket/folder/')
    cmd = ['aws', 's3api', 'list-objects-v2', '--bucket', bucket, '--prefix', prefix, '--delimiter', '/',
           '--query', 'Contents[].[Key,Size]', '--output', 'json']
    try:
        got = run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        raise Failed(f'{location}: listing it needs the aws command on the runner') from None
    if got.returncode:
        raise Failed(f'{location}: the job could not list it: {(got.stderr or "").strip()[-500:]}')
    names = [k[len(prefix):] for k, size in json.loads(got.stdout.strip() or 'null') or [] if size]
    if not names:
        raise Failed(f'{location} has no files directly in it')
    return names


def folder_dataset(location):
    """The folder's dataset name: the same for the same folder, so a re-run job or a second judge uses the same one."""
    parts = [p for p in location[len('s3://'):].split('/') if p]
    last = re.sub(r'[^A-Za-z0-9_.-]+', '-', parts[-1]).strip('-_.')[:60] or 'folder'
    return f'{last}-{digest("/".join(parts))}'


def judge_modality(api, a):
    """What the judge judges (images, text...): the kind of files its datasets hold."""
    rec = api.call('GET', f'/v1/pipelines/{urllib.parse.quote(a["judge"])}')
    v = api.call('GET', f'/v1/pipelines/{urllib.parse.quote(a["judge"])}/versions/{rec.get("version") or rec["latest_version"]}')
    return (v.get('settings') or {}).get('modality') or 'images'


def add_folders(api, a, names, lister=s3_names):
    """names with each S3 folder among them added as a dataset (or its file names replaced): -> dataset names."""
    out, modality = [], None
    for n in names:
        if is_folder(n):
            files, modality = lister(n), modality or judge_modality(api, a)
            got = api.call('POST', '/v1/datasets', {
                'name': folder_dataset(n), 'location': n, 'files': files, 'modality': modality,
                **({'environment': a['environment']} if a['environment'] else {})})
            log(f'{n}: dataset {got["name"]}, {got["file_count"]} of its {len(files)} files are {modality}')
            n = got['name']
        out.append(n)
    return out


def judge(api, a, dataset, tag):
    """-> the finished judge run."""
    data = {'input': dataset, **({'reference': a['reference']} if a['reference'] else {})}
    body = {'type': 'judge', 'pipeline_id': a['judge'], 'data': data}
    rec = api.call('POST', '/v1/executions', body, idempotency_key=f'{tag}-judge-{digest(body)}')
    return finished(api, rec, f'judge run on {dataset}', a['timeout'])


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


def reasons(api, eid, names):
    """The judge's reason for each of these files of its run: {file: reason}. Nothing on a failure: reasons
    only explain, so missing ones never fail the job."""
    if not names:
        return {}
    try:
        got = api.call('POST', f'/v1/executions/{urllib.parse.quote(eid)}/scores/details',
                       {'files': sorted(names), 'limit': min(200, len(names))})
    except Failed as e:
        log(f'::warning title=temperwork judge::no reasons for {eid}: {e}')
        return {}
    return {f['file']: why(f) for f in got.get('files') or []}


def why(f):
    """A file's reason: the steps it failed, else every step's. The comment shows only its start."""
    failed = [f'{s.get("name")}: {s.get("reason")}' for s in f.get('steps') or [] if s.get('passed') is False]
    return ' · '.join(failed) or f.get('reason') or ''


# --- the baseline ---

def judge_of(api, eid):
    """The judge's id, name and version a run used, from the run's context (None for what it can't say)."""
    try:
        j = api.call('GET', f'/v1/executions/{urllib.parse.quote(eid)}/context').get('judge') or {}
    except Failed:
        return {}
    return {'id': j.get('id'), 'name': j.get('name'), 'version': j.get('version')}


def baseline_version(api, a):
    """-> (version, label) the baseline names. Read before this run's document is saved: a pipeline with no
    version picked runs its latest, which that save would make this run's own."""
    b = a['baseline']
    if b == 'in-use':
        rec = api.call('GET', f'/v1/pipelines/{a["pipeline"]}')
        v = rec.get('version') or rec.get('latest_version')
        return v, f'v{v} (in use)'
    if re.fullmatch(r'v?\d+', b):
        return int(b.lstrip('v')), f'v{int(b.lstrip("v"))}'
    raise Failed(f'baseline: in-use, a version (v3) or a judge run id (ex-...), not {b!r}')


def judged_runs(api, a, version, exclude, n, judge_version):
    """(A run with this run's seed first, when it has one: the same randomness, so only the settings differ.)"""
    if a.get('seed') is not None:
        got = _judged_runs(api, a, version, exclude, n, judge_version, a['seed'])
        if got[1]:
            return got
    return _judged_runs(api, a, version, exclude, n, judge_version, None)


def _judged_runs(api, a, version, exclude, n, judge_version, seed):
    """The newest succeeded run of this version on the same input whose every output this judge's version
    has judged: -> (that run, [its judge run per output]). Else the newest judged by any version of the judge,
    else (the newest run with as many outputs, None), else (None, None)."""
    got = api.call('GET', q('/v1/executions', pipeline_id=a['pipeline'], version=version, dataset=a['input'],
                            type='inference', limit=20)).get('executions') or []
    fallback, older = None, None
    for w in got:
        if w['execution_id'] in exclude or w.get('parent_id') or w.get('status') != 'succeeded':
            continue
        rec = api.call('GET', f'/v1/executions/{urllib.parse.quote(w["execution_id"])}')
        if seed is not None and (rec.get('run') or {}).get('seed') != seed:
            continue
        outs = rec.get('outputs') or []
        if len(outs) != n:
            continue
        fallback = fallback or {**w, 'outputs': outs}
        same, any_ = [], []
        for o in outs:
            js = [x for x in api.call('GET', q('/v1/executions', pipeline_id=a['judge'], type='judge', dataset=o,
                                               limit=20)).get('executions') or []
                  if x.get('status') == 'succeeded' and x['execution_id'] not in exclude]
            mine = [x for x in js if judge_version is None or x.get('version') == judge_version]
            same.append(mine[0]['execution_id'] if mine else None)
            any_.append(js[0]['execution_id'] if js else None)
        if all(same):
            return {**w, 'outputs': outs}, same
        if all(any_) and older is None:
            older = ({**w, 'outputs': outs}, any_)
    if older:
        return older
    return fallback, None


def find_baseline(api, a, tag, run, judged, named):
    """named: (version, label) from baseline_version, or None for a judge run id.
    -> (label, [baseline judge run id per dataset judged], notes); ids None when there is none."""
    n, notes = len(judged), []
    if named is None:
        return f'run {a["baseline"]}', [a['baseline']] * n, notes
    version, label = named
    if not run.get('unsaved') and version == run.get('version'):
        notes.append(f'This run has the same settings as {label}: the baseline is an earlier run of them.')
    exclude = {run['execution_id'], *(j['execution_id'] for j in judged)}
    jv = judged[0].get('version') if judged else None
    base, ids = judged_runs(api, a, version, exclude, n, jv)
    stale = bool(ids) and jv is not None and any(
        api.call('GET', f'/v1/executions/{urllib.parse.quote(i)}').get('version') != jv for i in ids)
    run_missing = a['baseline_missing'] == 'run'
    if ids and not stale:
        return label, ids, notes
    if ids and not run_missing:
        notes.append(f'{label} was judged by another version of the judge: scores may differ for that alone.')
        return label, ids, notes
    if not run_missing:
        notes.append(f'No judged run of {label} on {a["input"]} yet: baseline-missing: run makes one.')
        return label, None, notes
    if base is None:
        log(f'baseline: running {label} on {a["input"]}')
        base = run_pipeline(api, a, tag, version=version, suffix='-base', key='base-run')
    return label, [judge(api, a, o, tag)['execution_id'] for o in base['outputs']], notes


def bootstrap(diffs, n_boot=2000, seed=0):
    """The mean of diffs with a 95% percentile range from resampling them with replacement (seeded: the same
    diffs give the same range), as studio/core/evalstats.py's paired_bootstrap does with one file a cluster."""
    if not diffs:
        return None
    rng, k = random.Random(seed), len(diffs)
    means = sorted(sum(diffs[rng.randrange(k)] for _ in range(k)) / k for _ in range(n_boot))
    r = lambda x: round(x, 4)   # noqa: E731
    return {'diff': r(sum(diffs) / k), 'lo': r(means[int(0.025 * n_boot)]), 'hi': r(means[min(n_boot - 1, int(0.975 * n_boot))])}


def compare(cur, base, label, link=None):
    """This judgement against the baseline's, file by file (by name)."""
    was = {f['file']: f.get('score') for f in base.get('files') or []}
    rows = [{'file': f['file'], 'score': f['score'], 'was': was[f['file']], 'change': round(f['score'] - was[f['file']], 4)}
            for f in cur.get('files') or [] if f.get('score') is not None and was.get(f['file']) is not None]
    d = bootstrap([x['change'] for x in rows])
    verdict = None
    if d:
        verdict = ('same' if d['lo'] == d['hi'] == 0 else 'better' if d['lo'] > 0 else 'worse' if d['hi'] < 0 else 'luck')
    bsteps = {s['step']: s.get('score') for s in base.get('steps') or []}
    score, was_score = cur.get('score'), base.get('score')
    return {'label': label, 'execution_id': base.get('execution_id'), 'link': link,
            'score': was_score, 'change': None if score is None or was_score is None else round(score - was_score, 4),
            'steps': [{'step': s['step'], 'name': s.get('name'), 'was': bsteps.get(s['step'])} for s in cur.get('steps') or []],
            'files_compared': len(rows), 'better': sum(x['change'] > 0 for x in rows),
            'worse': sum(x['change'] < 0 for x in rows), 'diff': d, 'verdict': verdict,
            'drops': sorted(rows, key=lambda x: (x['change'], x['file']))}


# --- the step ---

def fmt(x):
    return '' if x is None else f'{x:.3f}' if isinstance(x, float) else str(x)


def write(env, name, text):
    if env.get(name):
        with open(env[name], 'a', encoding='utf-8') as f:
            f.write(text)


def explain(api, results, show):
    """The judge's reasons on each dataset's lowest files and biggest drops, put on those files."""
    for r in results:
        b = r.get('baseline') or {}
        b['drops'] = [x for x in b.get('drops') or [] if x['change'] < 0][:show]
        low = sorted(r.get('files') or [], key=lambda f: (f['score'], f['file']))[:show]
        said = reasons(api, r['execution_id'], {f['file'] for f in low} | {x['file'] for x in b['drops']}) if show else {}
        for f in low + b['drops']:
            if f['file'] in said:
                f['reason'] = said[f['file']]


def main(env=None, api=None):
    env = os.environ if env is None else env
    results, errors, judge_info = [], [], {}
    try:
        a = inputs(env)
    except Failed as e:
        a = None
        errors.append(str(e))
        log(f'::error::{e}')
    api = api or Api(env.get('TEMPERWORK_API_KEY', ''), env.get('TEMPERWORK_URL') or 'https://temperwork.com')
    tag = run_tag(env)
    try:
        if a is None:
            raise Failed(errors.pop())
        if not a['judge']:
            raise Failed('judge: the judge\'s id')
        run, named = None, None
        if a['baseline'] and not a['baseline'].startswith('ex-'):
            if not a['pipeline']:
                raise Failed('baseline: with datasets (no pipeline), a judge run id (ex-...)')
            named = baseline_version(api, a)
        datasets = add_folders(api, a, a['datasets'])
        if is_folder(a['reference']):
            a['reference'] = add_folders(api, a, [a['reference']])[0]
        if a['pipeline']:
            if not a['input']:
                raise Failed('input: the dataset the pipeline runs on')
            if a['validate']:
                validate(api, a, tag)
            run = run_pipeline(api, a, tag)
            datasets += run['outputs']
        if not datasets:
            raise Failed('datasets: what to judge (or pipeline and input)')
        judged = []
        for d in datasets:
            done = judge(api, a, d, tag)
            judged.append(done)
            r = {'dataset': d, **scores(api, done['execution_id'])}   # the scores name only the run
            results.append(r)
            log(f'{d}: score {fmt(r.get("score"))} over {r.get("files_count")} files')
        judge_info = {'id': a['judge'], **{k: v for k, v in judge_of(api, judged[0]['execution_id']).items() if v}}
        if a['baseline']:
            label, ids, notes = find_baseline(api, a, tag, run, judged, named)
            for n in notes:
                log(f'baseline: {n}')
            for r, bid in zip(results, ids or [None] * len(results)):
                if bid is None:
                    r['baseline'] = {'label': label, 'notes': notes}
                    continue
                base = scores(api, bid)
                r['baseline'] = {**compare(r, base, label, ((base.get('links') or {}).get('run') or {}).get('app')), 'notes': notes}
                log(f'{r["dataset"]}: {fmt(r["baseline"]["change"])} against {label} ({bid})')
        explain(api, results, a['details'])
        if a['set_in_use'] and run:
            api.call('POST', f'/v1/pipelines/{a["pipeline"]}/update', {'version': run['version']})
            log(f'v{run["version"]} is now the version in use')
    except Failed as e:
        errors.append(str(e))
        log(f'::error::{e}')
    # A file of its own for each judge step: a check reads its judge's scores, whichever ran last.
    path = os.path.join(env.get('RUNNER_TEMP') or '.', f'temperwork-scores-{tag}-{uuid.uuid4().hex[:8]}.json')
    data = {'judge': judge_info, 'datasets': results, 'errors': errors}
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
    last = results[-1] if results else {}
    lb = last.get('baseline') or {}
    write(env, 'GITHUB_OUTPUT', f'scores-file={path}\nscore={fmt(last.get("score"))}\n'
                                f'baseline-score={fmt(lb.get("score"))}\nchange={fmt(lb.get("change"))}\n')
    md = tw_report.render(data, a['details'] if a else 5)
    write(env, 'GITHUB_STEP_SUMMARY', md)
    if a and a['comment']:
        log(tw_report.upsert_comment(env, a['token'], tw_report.marker(a['judge']),
                                     lambda old: f'{tw_report.marker(a["judge"])}\n{md}'))
    return 0 if results and not errors else 1


if __name__ == '__main__':
    sys.exit(main())
