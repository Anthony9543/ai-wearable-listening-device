import assert from 'node:assert/strict';
import test from 'node:test';
import { navigationMode, syncAgeState } from './dashboard-ui/dashboard-state.mjs';

test('automatic layout uses measured insets and viewport shape', () => {
  const duo = {width:520, height:890, left:6, right:140};
  assert.equal(navigationMode(duo), 'right');
  assert.equal(navigationMode({...duo, right:0}), 'bottom');
  assert.equal(navigationMode({...duo, right:20}), 'bottom');
  assert.equal(navigationMode({...duo, left:140}), 'bottom');
  assert.equal(navigationMode({width:844,height:390,left:47,right:47}), 'bottom');
  assert.equal(navigationMode({width:844,height:390,left:0,right:55}), 'bottom');
  assert.equal(navigationMode({width:1280,height:800,left:0,right:0}), 'sidebar');
});

test('explicit layout overrides apply on desktop and mobile', () => {
  const desktop = {width:1280,height:800,left:0,right:0};
  assert.equal(navigationMode({...desktop, override:'right'}), 'right');
  assert.equal(navigationMode({...desktop, override:'bottom'}), 'bottom');
  assert.equal(navigationMode({...desktop, override:'unknown'}), 'sidebar');
});

test('sync age is neutral without a timestamp and changes after 1 h and 24 h', () => {
  const now = 90000;
  for (const last of [null, undefined, NaN, 0]) assert.equal(syncAgeState(last, now), 'unknown');
  assert.equal(syncAgeState(now + 1, now), 'fresh');
  assert.equal(syncAgeState(now - 3600, now), 'fresh');
  assert.equal(syncAgeState(now - 3601, now), 'stale');
  assert.equal(syncAgeState(now - 86400, now), 'stale');
  assert.equal(syncAgeState(now - 86401, now), 'very-stale');
});
