// Standard on-demand list rates in USD per million tokens for US pricing.
// https://aws.amazon.com/bedrock/pricing/
// https://assets.claude.com/a04aca860a54b7323e33f449706e9b43680e1346.pdf#page=9
// https://aws.amazon.com/products/ergo/pricing/
// https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-6-2-sol.html#model-card-openai-gpt-6-2-sol-pricing
// https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonBedrock/current/us-east-1/index.json
const rates = new Map([
  ['model-v1:bedrock:qwen.qwen3-coder-next', [0.50, 1.20]],
  ['model-v1:bedrock:us.amazon.ergo-1.0', [1.10, 3.30]],
  ['model-v1:bedrock:us.anthropic.claude-sonnet-4-6', [3.30, 16.50]],
  ['model-v1:bedrock:openai.gpt-oss-120b-1:0', [0.15, 0.60]],
  ['model-v1:bedrock:deepseek.v3.2', [0.62, 1.85]],
  ['model-v1:bedrock:mistral.devstral-2-123b', [0.40, 2.00]],
  ['model-v1:bedrock:minimax.minimax-m2.5', [0.30, 1.20]],
  ['model-v1:bedrock:moonshotai.kimi-k2.5', [0.60, 3.00]],

  // Other profiles and earlier selections may still appear in call history.
  ['model-v1:bedrock:global.amazon.ergo-1.0', [1.00, 3.00]],
  ['model-v1:bedrock:global.anthropic.claude-sonnet-4-6', [3.00, 15.00]],
  ['model-v1:bedrock:us.anthropic.claude-sonnet-5-5', [2.20, 11.00]],
  ['model-v1:bedrock:global.anthropic.claude-sonnet-5-5', [2.00, 10.00]],
  ['model-v1:bedrock:us.anthropic.claude-haiku-5-5', [0.11, 0.55]],
  ['model-v1:bedrock:global.anthropic.claude-haiku-5-5', [0.10, 0.50]],
  ['model-v1:bedrock:us.openai.gpt-6.2-sol', [2.20, 11.00]],
  ['model-v1:bedrock:global.openai.gpt-6.2-sol', [2.00, 10.00]],
]);

const longContextRates = new Map([
  ['model-v1:bedrock:us.anthropic.claude-haiku-5-5', {threshold: 100_000, price: [0.55, 2.75]}],
  ['model-v1:bedrock:global.anthropic.claude-haiku-5-5', {threshold: 100_000, price: [0.50, 2.50]}],
  ['model-v1:bedrock:us.openai.gpt-6.2-sol', {threshold: 272_000, price: [4.40, 16.50]}],
  ['model-v1:bedrock:global.openai.gpt-6.2-sol', {threshold: 272_000, price: [4.00, 15.00]}],
]);

export function estimatedCost(call) {
  const price = rates.get(call.backend);
  const {input_tokens: input, output_tokens: output} = call;
  if (!price || !Number.isSafeInteger(input) || input < 0 || !Number.isSafeInteger(output) || output < 0) {
    return null;
  }
  const longContext = longContextRates.get(call.backend);
  const [inputPrice, outputPrice] = longContext && input > longContext.threshold ? longContext.price : price;
  return (input * inputPrice + output * outputPrice) / 1_000_000;
}
