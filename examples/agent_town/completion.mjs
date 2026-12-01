import { ingest } from './server/hooks.js';
import { Store } from './server/store.js';

// Keep the event and its daily report on the same day across midnight.
const now = Date.now();
Date.now = () => now;

function completedTurn(reason) {
  const store = new Store();
  const sid = 'demo-session';
  const end = { sid, kind: 'turnEnd' };
  if (reason !== undefined) end.reason = reason;
  const reader = { sid, kind: 'toolStart', tool: 'Read', toolId: 'reader', sub: true, label: 'demo reader' };
  const events = [{ sid, kind: 'turnStart', cwd: '/demo/town' }, reader, end];
  if (reason !== 'interrupted') events.push({ ...end });
  ingest(store, { agent: 'demo', events });
  const { sessions, today } = store.snapshot();
  const detail = store.sessionDetail(sid);
  const report = store.report(1)[0];
  const ends = (detail?.timeline ?? []).filter(event => event.kind === 'turnEnd');
  const result = {
    statuses: [sessions[0]?.status, detail?.status],
    reasons: ends.map(event => event.reason),
    counts: [today.total?.turns, today.byAgent?.demo?.turns, detail?.today?.turns,
      report?.total?.turns, report?.byProject?.town?.turns],
    background: [sessions[0]?.current?.label ?? null, detail?.current?.label ?? null],
  };
  ingest(store, { agent: 'demo', sid, kind: 'toolEnd', toolId: 'reader' });
  const after = [store.snapshot().sessions[0], store.sessionDetail(sid)];
  return { ...result, afterToolEnd: after.map(session => session?.current === null) };
}

const actual = [completedTurn(), completedTurn('done'), completedTurn('interrupted')];
const done = {
  statuses: ['done', 'done'], reasons: ['done'], counts: [1, 1, 1, 1, 1],
  background: ['demo reader', 'demo reader'], afterToolEnd: [true, true],
};
const interrupted = { ...done, reasons: ['interrupted'], counts: [0, 0, 0, 0, 0], background: [null, null] };
if (JSON.stringify(actual) === JSON.stringify([done, done, interrupted])) {
  console.log('PASS');
} else {
  console.log('FAIL A normal end counts once and leaves a running child visible until it finishes. An interrupted end clears it.', actual);
  process.exitCode = 1;
}
