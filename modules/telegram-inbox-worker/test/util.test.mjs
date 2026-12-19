import assert from 'node:assert/strict';
import { test } from 'node:test';
import { constantTimeEqual, safeReason, toBase64 } from '../src/util.js';

test('constantTimeEqual: равные, разные, разной длины, не строки', async () => {
  assert.equal(await constantTimeEqual('abc', 'abc'), true);
  assert.equal(await constantTimeEqual('abc', 'abd'), false);
  assert.equal(await constantTimeEqual('abc', 'abcd'), false);
  assert.equal(await constantTimeEqual('', ''), true);
  assert.equal(await constantTimeEqual(undefined, 'a'), false);
  assert.equal(await constantTimeEqual(null, null), false);
});

test('toBase64: совпадает с Buffer, в том числе для больших массивов', () => {
  const small = new Uint8Array([0, 1, 2, 250, 255]);
  assert.equal(toBase64(small), Buffer.from(small).toString('base64'));
  const big = new Uint8Array(200_000).map((_, i) => i % 251);
  assert.equal(toBase64(big), Buffer.from(big).toString('base64'));
});

test('safeReason оставляет только безопасные символы и обрезает длину', () => {
  assert.equal(safeReason('notFound'), 'notFound');
  assert.equal(safeReason('a<b>"c"\n'), 'abc');
  assert.equal(safeReason('x'.repeat(200)).length, 60);
  assert.equal(safeReason(undefined), '');
});
