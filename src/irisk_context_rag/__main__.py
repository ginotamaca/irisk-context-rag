"""`python -m irisk_context_rag`, which `serve` uses to run each scheduled sync with this Python."""

from irisk_context_rag.cli import app

app(prog_name="irisk-rag")
