import test from 'node:test';
import assert from 'node:assert/strict';
import {CUSTOM_FIELDS, parseCriteria, validCriteria} from '../src/compiler_optimizer/web/static/strictness.mjs';

const inputs = () => Object.fromEntries(Object.entries(CUSTOM_FIELDS).map(([key, field]) => [key, String(field.initial)]));

test('custom text is trimmed and becomes only bounded numeric values', () => {
  const raw = inputs(); raw.variability_percent = ' 20.50 ';
  const result = parseCriteria(raw);
  assert.equal(result.variability_percent, 20.5);
  assert.ok(validCriteria(result));
  assert.equal(raw.variability_percent, ' 20.50 ');
});

test('empty, expressions, markup, signs, exponents, units and excessive precision are rejected', () => {
  for (const value of ['', ' ', 'NaN', 'Infinity', '1e2', '0x10', '1+2', '<script>',
    '-1', '+1', '10%', '1,000', '1.1234567', '9'.repeat(17), null, true]) {
    assert.throws(() => parseCriteria({...inputs(), variability_percent: value}), /enter a plain number/);
  }
});

test('every criterion enforces bounds, completeness and finite numeric JSON types', () => {
  for (const [key, field] of Object.entries(CUSTOM_FIELDS)) {
    for (const value of [field.min, field.max]) {
      assert.equal(parseCriteria({...inputs(), [key]: String(value)})[key], value);
    }
    assert.throws(() => parseCriteria({...inputs(), [key]: String(field.max + 1)}));
    const criteria = parseCriteria(inputs());
    for (const value of [NaN, Infinity, true, String(field.initial), null]) {
      assert.equal(validCriteria({...criteria, [key]: value}), false);
    }
    delete criteria[key];
    assert.equal(validCriteria(criteria), false);
  }
  assert.equal(validCriteria({...parseCriteria(inputs()), arbitrary: 1}), false);
});
