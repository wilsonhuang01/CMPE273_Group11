// Only plain decimal input becomes a numeric criterion. Never interpret expressions.
export const CUSTOM_FIELDS = {
  variability_percent: {label: 'Maximum measurement variability (%)', min: 0, max: 100, initial: 15},
  minimum_gain_percent: {label: "Minimum gain in the agent's objective (%)", min: .01, max: 99, initial: 5},
  memory_regression_percent: {label: 'Maximum memory regression (%)', min: 0, max: 100, initial: 20},
  runtime_regression_percent: {label: 'Maximum runtime regression for memory-focused proposals (%)', min: 0, max: 100, initial: 10},
  minimum_runtime_ms: {label: 'Minimum median runtime of each program (ms)', min: .001, max: 10000, initial: .5},
  significance_percent: {label: 'Significance level before comparison adjustments (%)', min: .0001, max: 10, initial: 5},
  weighted_gain_percent: {label: 'Minimum combined weighted gain (%)', min: 0, max: 99, initial: 1},
};

export function validCriteria(criteria) {
  return !!criteria && typeof criteria === 'object' && !Array.isArray(criteria) &&
    Object.keys(criteria).sort().join(',') === Object.keys(CUSTOM_FIELDS).sort().join(',') &&
    Object.entries(CUSTOM_FIELDS).every(([key, field]) => {
      const value = criteria[key];
      return typeof value === 'number' && Number.isFinite(value) && value >= field.min &&
        value <= field.max && Number(value.toFixed(6)) === value;
    });
}

export function parseCriteria(inputs) {
  const criteria = {};
  for (const [key, field] of Object.entries(CUSTOM_FIELDS)) {
    const raw = inputs[key];
    const clean = typeof raw === 'string' ? raw.trim() : '';
    const value = Number(clean);
    if (typeof raw !== 'string' || raw.length > 16 || !/^\d+(?:\.\d{1,6})?$/.test(clean) ||
        !Number.isFinite(value) || value < field.min || value > field.max) {
      const error = new Error(`${field.label}: enter a plain number from ${field.min} to ${field.max}, with at most six decimal places.`);
      error.field = key; throw error;
    }
    criteria[key] = value === 0 ? 0 : value;
  }
  if (!validCriteria(criteria)) throw new Error('Invalid custom criteria.');
  return criteria;
}
