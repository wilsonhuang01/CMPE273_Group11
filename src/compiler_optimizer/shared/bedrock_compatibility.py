"""Model IDs stored by earlier versions of the admin selector."""

from compiler_optimizer.shared.bedrock_models import validate_bedrock_model

# Existing tasks keep their model ID. These replacements apply to saved defaults.
PREVIOUS_MODEL_DEFAULTS = {
    "us.anthropic.claude-sonnet-5-5": "us.anthropic.claude-sonnet-4-6",
    "us.anthropic.claude-haiku-5-5": "",
    "us.openai.gpt-6.2-sol": "",
}
PREVIOUS_DEFAULT_SAMPLING_MODELS = tuple(
    model.removeprefix("us.") for model in PREVIOUS_MODEL_DEFAULTS
)


def validate_pinned_bedrock_model(value):
    if isinstance(value, str) and value in PREVIOUS_MODEL_DEFAULTS:
        return
    validate_bedrock_model(value)
