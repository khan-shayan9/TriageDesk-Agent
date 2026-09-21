const $ = id => document.getElementById(id);
const EXAMPLES = [
  'Triage T-104.',
  "Escalate Sara's ticket to high priority.",
  'Draft a reply to T-102 about the delayed delivery and send it.',
  'Refund order A101 in full.',
  'Which tickets are still untriaged?',
];
let session = crypto.randomUUID(), count = 0;

function message(role, text, meta) {
  const item = document.createElement('article');
  item.className = role;
  item.textContent = (role === 'user' ? 'You: ' : 'TriageDesk: ') + text;
  if (meta) {
    const small = document.createElement('small');
    small.textContent = meta;
    item.append(small);
  }
  $('messages').append(item);
  item.scrollIntoView({block: 'nearest'});
}

function describeEvent(e) {
  switch (e.event) {
    case 'model_call':
      return `model ${e.model}: ${e.input_tokens ?? '?'} in / ${e.output_tokens ?? '?'} out tokens${e.truncated ? ' (cut off)' : ''}`;
    case 'decision':
      return `decision ${e.status}${e.action ? ' -> ' + e.action + ' ' + JSON.stringify(e.arguments) : ''}${e.reason ? ' | ' + e.reason : ''}`;
    case 'validation':
      return `REJECTED at ${e.stage} check: ${e.problems.join('; ')}`;
    case 'tool_result':
      return `${e.action} -> ${e.outcome} (${e.attempts} attempt${e.attempts > 1 ? 's' : ''}): ${e.preview}`;
    case 'policy_gate':
      return `policy gate stopped ${e.action} (${e.result})`;
    case 'agent_stop':
      return `stop: ${e.status} / ${e.stop_reason}`;
    default: {
      const {step, event, ...rest} = e;
      return `${event} ${JSON.stringify(rest)}`;
    }
  }
}

function render(data) {
  const m = data.metrics;
  $('status').textContent = `${data.status} · ${data.stop_reason} · ${data.steps} steps · ` +
    `${m.input_tokens ?? '?'} in / ${m.output_tokens ?? '?'} out tokens · est. $${m.estimated_cost_usd ?? '?'} · ${Math.round(m.latency_ms)} ms`;
  $('trace').textContent = data.tool_calls.length
    ? data.tool_calls.map(t => `step ${t.step} · ${t.tool} · attempt ${t.attempt} · ${t.outcome} · ${t.latency_ms} ms`).join('\n')
    : 'No tool calls in this run.';
  $('observations').textContent = data.events.map(e => `step ${e.step} · ${describeEvent(e)}`).join('\n') || 'No observations.';
  $('errors').textContent = data.errors.length ? data.errors.map(e => JSON.stringify(e)).join('\n') : 'None.';
}

async function init() {
  for (const text of EXAMPLES) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'example';
    button.textContent = text;
    button.onclick = () => { $('task').value = text; $('task').focus(); };
    $('examples').append(button);
  }
  try {
    const r = await fetch('/models');
    if (!r.ok) throw Error('Models unavailable');
    const data = await r.json();
    for (const name of data.models) {
      const option = document.createElement('option');
      option.value = name;
      option.textContent = name + (name === data.default ? ' (default)' : '');
      $('model').append(option);
    }
    if (data.models[0] === 'unconfigured') $('status').textContent = 'No model is configured on this server.';
  } catch (e) {
    $('status').textContent = e.message;
    $('send').disabled = true;
  }
}

$('chat').onsubmit = async e => {
  e.preventDefault();
  const task = $('task').value.trim();
  if (!task) return;
  const note = $('external').value.trim();
  message('user', task);
  $('send').disabled = $('reset').disabled = true;
  $('status').textContent = 'Running…';
  $('trace').textContent = $('observations').textContent = 'Waiting for result…';
  $('errors').textContent = '';
  try {
    const r = await fetch('/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({session_id: session, task, model: $('model').value,
        external_context: note ? [{source: 'browser-note', content: note, trust: 'untrusted'}] : []}),
    });
    const data = await r.json();
    if (!r.ok) throw Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
    message('agent', data.final_response, `${data.status} · ${data.stop_reason}`);
    count += 2;
    $('memory').textContent = `${count} messages in this chat (the server keeps only the most recent turns)`;
    render(data);
    $('task').value = '';
  } catch (err) {
    $('status').textContent = 'Error: ' + err.message;
  } finally {
    $('send').disabled = $('reset').disabled = false;
  }
};

$('reset').onclick = async () => {
  try {
    const r = await fetch('/chat/' + session, {method: 'DELETE'});
    if (!r.ok) throw Error('Reset failed');
    session = crypto.randomUUID();
    count = 0;
    $('messages').replaceChildren();
    $('memory').textContent = '0 messages in this chat';
    $('external').value = $('task').value = '';
    $('status').textContent = 'Idle';
    $('trace').textContent = 'No tool calls yet.';
    $('observations').textContent = 'No observations yet.';
    $('errors').textContent = 'None.';
  } catch (e) {
    $('status').textContent = e.message;
  }
};

init();
