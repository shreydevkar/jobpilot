from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from jobpilot.llm.claude_cli import ClaudeCLI, ClaudeCLIError, QuotaExhausted

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "prompts"),
    autoescape=False,  # prompts are plain text, not HTML
    keep_trailing_newline=False,
)


def render_prompt(name: str, **context) -> str:
    """Render a prompt template from llm/prompts/, e.g. render_prompt('classify_sponsorship', job_description=...)."""
    return _env.get_template(f"{name}.j2").render(**context)


__all__ = ["ClaudeCLI", "ClaudeCLIError", "QuotaExhausted", "render_prompt"]
