import assert from 'node:assert/strict';
import test from 'node:test';
import {estimatedCost} from '../src/compiler_optimizer/web/static/model-cost.mjs';

const qwen = 'model-v1:bedrock:qwen.qwen3-coder-next';
const sonnetUS = 'model-v1:bedrock:us.anthropic.claude-sonnet-4-6';
const sonnetGlobal = 'model-v1:bedrock:global.anthropic.claude-sonnet-4-6';

test('estimates each model and profile using both token counts', () => {
  const usage = {input_tokens: 1_000_000, output_tokens: 2_000_000};
  assert.equal(estimatedCost({...usage, backend: qwen}), 2.90);
  assert.equal(estimatedCost({...usage, backend: sonnetUS}), 36.30);
  assert.equal(estimatedCost({...usage, backend: sonnetGlobal}), 33);
});

test('preserves recorded zero usage and leaves unpriced calls unavailable', () => {
  const call = {backend: qwen, input_tokens: 0, output_tokens: 0};
  assert.equal(estimatedCost(call), 0);
  assert.equal(estimatedCost({...call, input_tokens: 1}), 0.0000005);
  assert.equal(estimatedCost({...call, output_tokens: null}), null);
  assert.equal(estimatedCost({...call, input_tokens: -1}), null);
  assert.equal(estimatedCost({...call, backend: 'model-v1:replay:qwen.qwen3-coder-next'}), null);
});

test('retains cost estimates and long-context rates for previous selections', () => {
  const cost = (modelId, input_tokens, output_tokens) =>
    estimatedCost({backend: `model-v1:bedrock:${modelId}`, input_tokens, output_tokens});
  assert.equal(cost('us.anthropic.claude-sonnet-5-5', 0, 1_000_000), 11);
  assert.equal(cost('us.anthropic.claude-haiku-5-5', 100_000, 0), 0.011);
  assert.equal(cost('us.anthropic.claude-haiku-5-5', 200_000, 200_000), 0.66);
  assert.equal(cost('us.openai.gpt-6.2-sol', 272_000, 0), 0.5984);
  assert.equal(cost('us.openai.gpt-6.2-sol', 1_000_000, 1_000_000), 20.9);
});

test('prices all eight selectable models at US on-demand rates', () => {
  const cost = modelId => estimatedCost({backend: `model-v1:bedrock:${modelId}`,
    input_tokens: 1_000_000, output_tokens: 1_000_000});
  assert.equal(cost('qwen.qwen3-coder-next'), 1.7);
  assert.equal(cost('us.amazon.ergo-1.0'), 4.4);
  assert.equal(cost('us.anthropic.claude-sonnet-4-6'), 19.8);
  assert.equal(cost('openai.gpt-oss-120b-1:0'), 0.75);
  assert.equal(cost('deepseek.v3.2'), 2.47);
  assert.equal(cost('mistral.devstral-2-123b'), 2.40);
  assert.equal(cost('minimax.minimax-m2.5'), 1.50);
  assert.equal(cost('moonshotai.kimi-k2.5'), 3.60);
});
