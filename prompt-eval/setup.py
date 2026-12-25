"""Put this example's test questions, pipeline and judge in temperwork, once.

Each run looks for them by name and makes only what is missing, so the
workflow needs nothing but an API key. A dataset and a judge are named by what
is in them: change a question or judge.json and the next run makes a new one,
leaving the ones your main branch is compared on as they are.

Writes pipeline, judge and input (what the temperwork action takes) to
GITHUB_OUTPUT. Python's standard library only.
"""

import hashlib
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
URL = (os.environ.get('TEMPERWORK_URL') or 'https://temperwork.com').rstrip('/')
KEY = os.environ.get('TEMPERWORK_API_KEY', '')


def call(method, path, body=None):
    raw = isinstance(body, bytes)
    data = body if raw or body is None else json.dumps(body).encode()
    req = urllib.request.Request(URL + path, data=data, method=method, headers={
        'Authorization': f'Bearer {KEY}', 'Accept': 'application/json',
        'Content-Type': 'application/octet-stream' if raw else 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == 'GET':
            return None
        sys.exit(f'::error::{method} {path}: {e.code} {e.read().decode(errors="replace")[:500]}')


def short_hash(*parts):
    return hashlib.sha256(b'\0'.join(parts)).hexdigest()[:8]


def questions():
    files = sorted((HERE / 'questions').glob('*.txt'))
    name = 'prompt-eval-' + short_hash(*(x for f in files for x in (f.name.encode(), f.read_bytes())))
    there = call('GET', f'/v1/datasets/{name}/files?limit=200')
    have = {f['name'] for f in (there or {}).get('files') or []}
    if there is None:
        call('POST', '/v1/datasets', {'name': name, 'modality': 'text'})
    for f in files:
        if f.name not in have:
            call('POST', f'/v1/datasets/{name}/files?' + urllib.parse.urlencode({'file': f.name, 'modality': 'text'}),
                 f.read_bytes())
    return name


def saved(document, name):
    """The id of the pipeline or judge of this name, made from the document if there is none."""
    found = call('GET', '/v1/pipelines?' + urllib.parse.urlencode({'q': name, 'limit': 200}))['pipelines']
    for p in found:
        if p['name'] == name and p['kind'] == document['kind']:
            return p['pipeline_id']
    return call('POST', '/v1/pipelines/import', {'document': document, 'name': name})['pipeline']['pipeline_id']


def main():
    if not KEY:
        sys.exit('::error::No API key. Make one on temperwork.com (Account, API keys: read and write) and save it as '
                 'the repository secret TEMPERWORK_API_KEY.')
    pipeline = json.loads(pathlib.Path(sys.argv[1]).read_text())   # pipeline.json with the prompt in it
    judge = json.loads((HERE / 'judge.json').read_text())
    judge_name = f'{judge["name"]} {short_hash(json.dumps(judge, sort_keys=True).encode())}'
    out = {'pipeline': saved(pipeline, pipeline['name']), 'judge': saved(judge, judge_name), 'input': questions()}
    lines = ''.join(f'{k}={v}\n' for k, v in out.items())
    print(lines, end='')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
            f.write(lines)


main()
