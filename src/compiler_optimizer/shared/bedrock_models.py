"""Bedrock model choices for new tasks."""

from compiler_optimizer.shared.manifest import require

BEDROCK_MODELS = {
    "qwen.qwen3-coder-next": "Qwen3 Coder Next",
    "us.amazon.ergo-1.0": "Amazon Ergo 1.0 (US inference profile)",
    "us.anthropic.claude-sonnet-4-6": "Claude Sonnet 4.6 (US inference profile)",
    "openai.gpt-oss-120b-1:0": "GPT-OSS 120B",
    "deepseek.v3.2": "DeepSeek V3.2",
    "mistral.devstral-2-123b": "Mistral Devstral 2 123B",
    "minimax.minimax-m2.5": "MiniMax M2.5",
    "moonshotai.kimi-k2.5": "Kimi K2.5",
}

# Ergo uses Bedrock's default sampling across its inference profiles.
DEFAULT_SAMPLING_MODELS = ("amazon.ergo-1.0",)


def validate_bedrock_model(value):
    require(
        isinstance(value, str) and (not value or value in BEDROCK_MODELS),
        "unsupported Bedrock model",
    )
