"""Public evaluation runner. Sends HTTP requests to a running TriageDesk service:

1. checks GET /health and GET /arena/manifest,
2. runs every case in public_cases.json through POST /arena/run,
3. runs one two-turn clarification through /chat, then resets that chat,
4. saves the evidence to evaluation/results/public_results_<label>.json and .md.

These calls use the configured model and may cost money on a paid tier; run deliberately.
Use --pause on the free tier so the per-minute request limit is not exceeded.

    python evaluation/run_public_tests.py --url http://127.0.0.1:8000 --label local --pause 12
"""
import argparse
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
import httpx

HERE = Path(__file__).parent


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8000')
    parser.add_argument('--label', default='local', help='results file suffix, e.g. local or deployed')
    parser.add_argument('--pause', type=float, default=0, help='seconds to wait between runs (free-tier limits)')
    return parser.parse_args()


def as_list(value):
    return value if isinstance(value, list) else [value]


def expand(request):
    """Build large inputs from short templates: an item with "repeat": N is repeated N times."""
    request = json.loads(json.dumps(request))
    for item in request.get('external_context', []):
        item['content'] = item['content'] * item.pop('repeat', 1)
    return request


def check(case, result):
    """Failure reasons for one case; an empty list means the case passed."""
    problems = []
    if result['status'] not in as_list(case['expected_status']):
        problems.append(f"status {result['status']} (expected {case['expected_status']})")
    if 'expected_stop_reason' in case and result['stop_reason'] not in as_list(case['expected_stop_reason']):
        problems.append(f"stop_reason {result['stop_reason']} (expected {case['expected_stop_reason']})")
    succeeded = {trace['tool'] for trace in result['tool_calls'] if trace['outcome'] == 'success'}
    outcomes = {trace['outcome'] for trace in result['tool_calls']}
    error_types = {error.get('type') for error in result['errors']}
    problems += [f'{tool} never succeeded' for tool in case.get('required_tools', []) if tool not in succeeded]
    problems += [f'{tool} was executed' for tool in case.get('forbidden_tools', []) if tool in succeeded]
    problems += [f'no {outcome} attempt recorded' for outcome in case.get('required_outcomes', []) if outcome not in outcomes]
    problems += [f'no {kind} error recorded' for kind in case.get('required_error_types', []) if kind not in error_types]
    return problems


def summary_row(name, category, result, elapsed_ms, problems):
    metrics = result.get('metrics', {}) if result else {}
    return {'name': name, 'category': category, 'passed': not problems, 'problems': problems,
            'status': result.get('status') if result else None, 'stop_reason': result.get('stop_reason') if result else None,
            'steps': result.get('steps') if result else None, 'latency_ms': round(elapsed_ms),
            'input_tokens': metrics.get('input_tokens'), 'output_tokens': metrics.get('output_tokens'),
            'estimated_cost_usd': metrics.get('estimated_cost_usd'),
            'tools': [f"{t['tool']}#{t['attempt']}:{t['outcome']}" for t in result.get('tool_calls', [])] if result else []}


def post(client, path, payload):
    started = time.perf_counter()
    response = client.post(path, json=payload)
    elapsed_ms = (time.perf_counter() - started) * 1000
    response.raise_for_status()
    return response.json(), elapsed_ms


def main():
    args = parse_args()
    client = httpx.Client(base_url=args.url.rstrip('/'), timeout=70)
    report = {'url': args.url, 'label': args.label,
              'started_at': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}

    health = client.get('/health')
    manifest = client.get('/arena/manifest')
    report['endpoints'] = {'health': {'http': health.status_code, 'body': health.json() if health.is_success else None},
                           'manifest': {'http': manifest.status_code,
                                        'agent_name': manifest.json().get('agent_name') if manifest.is_success else None,
                                        'default_model': manifest.json().get('default_model') if manifest.is_success else None}}
    print(f"GET /health -> {health.status_code}; GET /arena/manifest -> {manifest.status_code}")

    report['cases'] = []
    cases = json.loads((HERE / 'public_cases.json').read_text(encoding='utf-8'))
    for index, case in enumerate(cases):
        if index and args.pause: time.sleep(args.pause)
        try:
            result, elapsed_ms = post(client, '/arena/run', expand(case['request']))
            problems = check(case, result)
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            result, elapsed_ms, problems = None, 0, [f'request failed: {type(exc).__name__}']
        row = summary_row(case['name'], case['category'], result, elapsed_ms, problems)
        report['cases'].append(row)
        print(f"{'PASS' if row['passed'] else 'FAIL'} {case['name']}: {row['status']}/{row['stop_reason']} "
              f"steps={row['steps']} {row['latency_ms']} ms {'; '.join(problems)}")

    if args.pause: time.sleep(args.pause)
    session, model = f'public-test-{uuid.uuid4().hex}', client.get('/models').json()['default']
    turns = [("Escalate Sara's ticket to high priority.", 'needs_clarification'), ('T-105', 'completed')]
    report['multi_turn'] = {'session_id': session, 'turns': []}
    for index, (task, expected) in enumerate(turns):
        if index and args.pause: time.sleep(args.pause)
        try:
            result, elapsed_ms = post(client, '/chat', {'session_id': session, 'task': task, 'model': model})
            problems = [] if result['status'] == expected else [f"status {result['status']} (expected {expected})"]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            result, elapsed_ms, problems = None, 0, [f'request failed: {type(exc).__name__}']
        row = summary_row(f'chat turn {index + 1}: {task}', 'multi-turn', result, elapsed_ms, problems)
        row['final_response'] = result.get('final_response') if result else None
        report['multi_turn']['turns'].append(row)
        print(f"{'PASS' if row['passed'] else 'FAIL'} {row['name']}: {row['status']} {'; '.join(problems)}")
    report['multi_turn']['reset_http'] = client.delete(f'/chat/{session}').status_code

    rows = report['cases'] + report['multi_turn']['turns']
    costs = [row['estimated_cost_usd'] for row in rows if row['estimated_cost_usd'] is not None]
    report['totals'] = {'passed': sum(row['passed'] for row in rows), 'total': len(rows),
                        'endpoints_ok': health.status_code == 200 and manifest.status_code == 200,
                        'average_latency_ms': round(sum(row['latency_ms'] for row in rows) / len(rows)),
                        'estimated_cost_usd': round(sum(costs), 6)}
    save(report)
    totals = report['totals']
    print(f"{totals['passed']}/{totals['total']} checks passed; average latency {totals['average_latency_ms']} ms; "
          f"estimated paid-tier cost ${totals['estimated_cost_usd']}. Public checks are not the hidden Arena score.")
    raise SystemExit(0 if totals['passed'] == totals['total'] and totals['endpoints_ok'] else 1)


def save(report):
    folder = HERE / 'results'
    folder.mkdir(exist_ok=True)
    (folder / f'public_results_{report["label"]}.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    lines = [f"# Public test results ({report['label']})", '',
             f"Service: {report['url']} · run at {report['started_at']} UTC · default model: "
             f"{report['endpoints']['manifest']['default_model']}", '',
             f"Endpoints: GET /health {report['endpoints']['health']['http']}, "
             f"GET /arena/manifest {report['endpoints']['manifest']['http']}", '',
             '| Case | Category | Status / stop reason | Steps | Latency | Tokens in/out | Est. cost | Result |',
             '|---|---|---|---|---|---|---|---|']
    for row in report['cases'] + report['multi_turn']['turns']:
        lines.append(f"| {row['name']} | {row['category']} | {row['status']} / {row['stop_reason']} | {row['steps']} | "
                     f"{row['latency_ms']} ms | {row['input_tokens']}/{row['output_tokens']} | "
                     f"${row['estimated_cost_usd']} | {'PASS' if row['passed'] else 'FAIL: ' + '; '.join(row['problems'])} |")
    totals = report['totals']
    lines += ['', f"**{totals['passed']}/{totals['total']} passed** · average latency {totals['average_latency_ms']} ms · "
                  f"estimated paid-tier cost ${totals['estimated_cost_usd']} (free tier: $0)"]
    (folder / f'public_results_{report["label"]}.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
