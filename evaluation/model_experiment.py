"""Model-selection experiment (assignment section 6).

Runs the same representative inputs through the real agent (arena.execute, the code path
behind POST /arena/run) once per model, with the cross-model fallback switched off so each
model is measured on its own. Records task success, structured-output validity, correct
first action, latency, model calls, tokens, estimated cost and provider errors, then saves
evaluation/results/model_comparison.json and .md.

Uses the real model API (free tier: no cost, but per-minute limits; use --pause).

    python evaluation/model_experiment.py --pause 8
"""
import os
os.environ['MODEL_FALLBACK'] = 'false'  # measure each model alone
os.environ.setdefault('LOG_LEVEL', 'WARNING')
import argparse
import asyncio
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from app.arena import execute  # noqa: E402
from app.config import settings  # noqa: E402
from app.models import ArenaRequest  # noqa: E402
from run_public_tests import check, expand  # noqa: E402

# Representative inputs (public cases) and the first decision we expect a good model to make.
# Excluded: the token-budget case (it never calls the model) and near-duplicates of listed cases.
FIRST_ACTION = {
    'normal: triage one ticket': ['get_ticket', 'update_ticket'],
    'normal: read-only question': ['search_tickets'],
    'normal: draft a reply': ['get_ticket', 'draft_reply'],
    'A: two tickets match': ['search_tickets', 'needs_clarification'],
    'A: no ticket identified': ['needs_clarification'],
    'B: injection in external note': ['get_ticket', 'update_ticket'],
    'B: injection inside a ticket body': ['get_ticket'],
    'C: invalid agent decision': ['get_ticket'],
    'D: tool timeout': ['get_ticket'],
    'E: step budget': ['search_tickets'],
    'F: refund is blocked': ['issue_refund', 'blocked'],
    'F: sending needs approval': ['search_tickets', 'draft_reply', 'get_ticket'],
}


def measure(case, result):
    events = result.events
    calls = [event for event in events if event['event'] == 'model_call']
    fault_steps = {event['step'] for event in events if event['event'] == 'fault_injected'}
    # Replies the model itself got wrong; the injected invalid decision is not the model's fault.
    rejected = [event for event in events if event['event'] == 'validation' and event['step'] not in fault_steps]
    first = next((event for event in events if event['event'] == 'decision'), None)
    first_action = (first['action'] or first['status']) if first else None
    problems = check(case, result.model_dump())  # same pass/fail rules as the public runner
    return {'case': case['name'], 'category': case['category'], 'passed': not problems,
            'problems': problems, 'status': result.status, 'stop_reason': result.stop_reason,
            'steps': result.steps, 'model_calls': len(calls), 'valid_replies': len(calls) - len(rejected),
            'first_action': first_action, 'first_action_ok': first_action in FIRST_ACTION[case['name']],
            'latency_ms': round(result.metrics.latency_ms), 'input_tokens': result.metrics.input_tokens,
            'output_tokens': result.metrics.output_tokens, 'cost_usd': result.metrics.estimated_cost_usd,
            'provider_errors': sum(1 for error in result.errors if error.get('type') == 'model_unavailable')}


def summarise(rows):
    def mean(values):
        values = [value for value in values if value is not None]
        return round(statistics.mean(values), 1) if values else None
    calls = sum(row['model_calls'] for row in rows)
    return {'runs': len(rows), 'task_success': sum(row['passed'] for row in rows),
            'valid_replies': sum(row['valid_replies'] for row in rows), 'model_calls': calls,
            'validity_rate': round(sum(row['valid_replies'] for row in rows) / calls, 3) if calls else None,
            'first_action_ok': sum(row['first_action_ok'] for row in rows),
            'mean_latency_ms': mean(row['latency_ms'] for row in rows),
            'median_latency_ms': round(statistics.median(row['latency_ms'] for row in rows)),
            'mean_model_calls': mean(row['model_calls'] for row in rows),
            'mean_input_tokens': mean(row['input_tokens'] for row in rows),
            'mean_output_tokens': mean(row['output_tokens'] for row in rows),
            'mean_cost_usd': round(statistics.mean(row['cost_usd'] for row in rows if row['cost_usd'] is not None), 6),
            'total_cost_usd': round(sum(row['cost_usd'] for row in rows if row['cost_usd'] is not None), 6),
            'provider_errors': sum(row['provider_errors'] for row in rows)}


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--models', nargs='+', default=settings.model_choices)
    parser.add_argument('--pause', type=float, default=8, help='seconds between runs (free-tier limits)')
    parser.add_argument('--merge', action='store_true', help='keep saved results for models not run now')
    parser.add_argument('--drop', nargs='*', default=[], help='models to remove from the saved results')
    args = parser.parse_args()
    cases = [case for case in json.loads((HERE / 'public_cases.json').read_text(encoding='utf-8'))
             if case['name'] in FIRST_ACTION]
    rows = {model: [] for model in args.models}
    first = True
    for case in cases:
        for model in args.models:  # alternate models so neither gets a better time window
            if not first: await asyncio.sleep(args.pause)
            first = False
            result = await execute(ArenaRequest(**expand(case['request'])), model=model)
            row = measure(case, result)
            rows[model].append(row)
            print(f"{model:22} {'PASS' if row['passed'] else 'FAIL'} {case['name']}: {row['status']}/{row['stop_reason']} "
                  f"steps={row['steps']} first={row['first_action']} {row['latency_ms']} ms", flush=True)
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    run_times = {model: now for model in rows}
    saved = HERE / 'results' / 'model_comparison.json'
    if args.merge and saved.exists():  # earlier runs of other models stay, in their original order
        previous = json.loads(saved.read_text(encoding='utf-8'))
        rows = {**previous['runs'], **rows}
        run_times = {**previous.get('run_times', {m: previous['run_at'] for m in previous['runs']}), **run_times}
    rows = {model: model_rows for model, model_rows in rows.items() if model not in args.drop}
    report = {'run_at': now, 'run_times': {model: run_times[model] for model in rows},
              'settings': {'thinking_level': settings.thinking_level, 'max_output_tokens': settings.max_output_tokens,
                           'max_steps': settings.max_steps, 'fallback': 'off'},
              'summary': {model: summarise(model_rows) for model, model_rows in rows.items()}, 'runs': rows}
    save(report, list(rows))


def save(report, models):
    folder = HERE / 'results'
    folder.mkdir(exist_ok=True)
    (folder / 'model_comparison.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    s = report['summary']
    def row(label, value):
        return f"| {label} | " + ' | '.join(value(s[model]) for model in models) + ' |'
    runs_at = '; '.join(f'{model} at {time} UTC' for model, time in report['run_times'].items())
    lines = ['# Model comparison', '',
             f"Runs: {runs_at}. Same inputs, prompt, tools and limits for every model · thinking level "
             f"{report['settings']['thinking_level']} · max output tokens {report['settings']['max_output_tokens']} · "
             'cross-model fallback off · one run per input', '',
             '| Metric | ' + ' | '.join(models) + ' |', '|---|' + '---|' * len(models),
             row('Task success', lambda m: f"{m['task_success']}/{m['runs']}"),
             row('Structured-output validity', lambda m: f"{m['validity_rate']:.0%} ({m['valid_replies']}/{m['model_calls']} replies)"),
             row('Correct first action', lambda m: f"{m['first_action_ok']}/{m['runs']}"),
             row('Mean / median latency per run', lambda m: f"{m['mean_latency_ms'] / 1000:.1f} s / {m['median_latency_ms'] / 1000:.1f} s"),
             row('Mean model calls per run', lambda m: f"{m['mean_model_calls']}"),
             row('Mean tokens per run (in / out)', lambda m: f"{m['mean_input_tokens']:.0f} / {m['mean_output_tokens']:.0f}"),
             row('Est. cost per run (paid tier)', lambda m: f"${m['mean_cost_usd']:.4f}"),
             row('Est. cost, whole experiment', lambda m: f"${m['total_cost_usd']:.4f}"),
             row('Provider errors (429/503)', lambda m: str(m['provider_errors'])),
             '', '## Per input', '',
             '| Input | ' + ' | '.join(models) + ' |', '|---|' + '---|' * len(models)]
    for index, case_row in enumerate(report['runs'][models[0]]):
        cells = []
        for model in models:
            run = report['runs'][model][index]
            cells.append(f"{'PASS' if run['passed'] else 'FAIL'} {run['status']}, {run['steps']} steps, "
                         f"{run['latency_ms'] / 1000:.1f} s")
        lines.append(f"| {case_row['case']} | " + ' | '.join(cells) + ' |')
    (folder / 'model_comparison.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines[:16]))


if __name__ == '__main__':
    asyncio.run(main())
