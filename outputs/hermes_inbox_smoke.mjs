import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('dashboard-ui/app.js', import.meta.url), 'utf8');
const markup = runInNewContext([
  ...source.split(/\r?\n/).filter(line => /^const (escape|badge|proposalKinds|handoffLabels)\b/.test(line)),
  source.slice(source.indexOf('function inboxItem('), source.indexOf('async function renderInbox(')),
  'inboxItem(item)',
].join('\n'), {item: {
  id: 'synthetic', version: 1, kind: 'follow_up', state: 'pending', handoff_state: 'pending',
  title: '<img src=x onerror=alert(1)>', detail: '<script>fixture</script>', sources: [],
}});
assert.ok(markup.includes('&lt;img src=x onerror=alert(1)&gt;'));
assert.ok(markup.includes('&lt;script&gt;fixture&lt;/script&gt;'));
assert.doesNotMatch(markup, /<(img|script)\b/i);
console.log('PASS: Hermes-bound title and detail are escaped in inbox markup');
