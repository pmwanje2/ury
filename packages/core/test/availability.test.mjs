import assert from 'node:assert/strict';
import test from 'node:test';
import { availabilityPermissions } from '../src/availability.ts';

for (const role of ['Restaurant Kitchen', 'Chef']) {
  test(`${role} can mark sold out and needs approval to restore or change counts and resets`, () => {
    assert.deepEqual(availabilityPermissions([role]), {
      canMark: true,
      canRestore: false,
      canRequestRestoreWithPin: true,
    });
  });
}
