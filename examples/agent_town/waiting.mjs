import { applyHook, ingest } from './server/hooks.js';
import { Store } from './server/store.js';

// Log-backed agents use hooks to tell the dashboard when a user needs to act.
function waitingStates(agent, idField) {
  const store = new Store();
  store.agent(agent, { log: true });
  const sid = 'demo-session';
  const event = (kind, fields = {}) => ingest(store, { agent, sid, kind, ...fields });
  const hook = (name, toolId) => applyHook(store, agent, {
    session_id: sid, hook_event_name: name, [idField]: toolId, tool_name: 'Bash',
    tool_input: { description: 'demo task' },
  });
  const status = () => ({
    dashboard: store.snapshot().sessions.find(row => row.id === sid)?.status,
    detail: store.sessionDetail(sid)?.status,
  });

  event('turnStart');
  event('toolStart', { tool: 'Bash', toolId: 'background' });
  event('toolStart', { tool: 'Bash', toolId: 'needs-input' });
  const states = [status()];
  hook('PermissionRequest', 'needs-input');
  states.push(status());
  hook('PostToolUse', 'background');
  states.push(status());
  event('toolEnd', { toolId: 'background' });
  states.push(status());
  hook('PostToolUse', 'needs-input');
  states.push(status());
  return states;
}

const expected = ['working', 'waiting', 'waiting', 'waiting', 'working'].map(
  status => ({ dashboard: status, detail: status }),
);
const results = {
  codex: waitingStates('codex', 'tool_call_id'),
  claude: waitingStates('claude', 'tool_use_id'),
};
if (Object.values(results).every(states => JSON.stringify(states) === JSON.stringify(expected))) {
  console.log('PASS');
} else {
  console.log('FAIL Finishing the other tool must preserve the wait until the matching tool finishes.', results);
  process.exitCode = 1;
}
