"""Command line entry point. Commands only: the logic lives in other modules."""

import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, NoReturn

import psutil
import typer

from irisk_context_rag.chunking.chunker import TokenCounter, estimate_tokens
from irisk_context_rag.config import (
    AppConfig,
    ConfigError,
    ConfigNotFoundError,
    EmbeddingConfig,
    ServiceConfig,
    check_tag,
    config_path,
    config_warnings,
    home_dir,
    load_config,
    models_dir,
)
from irisk_context_rag.connectors.base import (
    ConnectorNotEnabledError,
    SourceConnector,
    SourceRefusedError,
    UnsupportedSourceError,
)
from irisk_context_rag.connectors.registry import connector_for
from irisk_context_rag.doctor import run_checks
from irisk_context_rag.embedding.download import (
    ModelSetupError,
    download_models,
    download_sizes_mb,
    folder_size_bytes,
    model_problems,
)
from irisk_context_rag.embedding.embedder import (
    ModelSet,
    ModelsNotReadyError,
    check_ready,
    load_embedder,
    load_tokenizer,
    read_ready_file,
)
from irisk_context_rag.embedding.install import install_models_from
from irisk_context_rag.index.manifest import (
    COMPLETE,
    DocumentRecord,
    Manifest,
    ManifestError,
    RunCounts,
    RunRecord,
    open_manifest,
    open_manifest_read_only,
)
from irisk_context_rag.index.reader import open_reader
from irisk_context_rag.index.schema import collection_name
from irisk_context_rag.index.writer import (
    IndexMismatchError,
    IndexWriteError,
    IndexWriter,
    open_writer,
)
from irisk_context_rag.ingest.lock import IngestLock, LockBusyError
from irisk_context_rag.ingest.pipeline import (
    DocumentResult,
    IndexTarget,
    Outcome,
    prepare_chunks,
    remove_document,
    run_ingest,
    run_refresh,
)
from irisk_context_rag.models import Chunk, ProjectScope, Resolution
from irisk_context_rag.parsing.base import ParseError
from irisk_context_rag.retrieval.evaluate import (
    HIT_AT,
    RANKS_CHECKED,
    EvaluationError,
    QuestionResult,
    Spread,
    Summary,
    load_questions,
    questions_path,
    summarize,
    unmatched_expectations,
)
from irisk_context_rag.retrieval.evaluate import evaluate as evaluate_questions
from irisk_context_rag.retrieval.evidence import DEFAULT_LIMITS, Evidence, IndexInfo, Location
from irisk_context_rag.retrieval.search import (
    SearchInputError,
    SearchTarget,
    check_chunk_id,
    check_query,
    check_top_k,
    document_paths,
    make_filters,
    search_target,
    show_chunk,
)
from irisk_context_rag.retrieval.search import search as run_search
from irisk_context_rag.service.keys import KeysMissingError, ensure_keys
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import (
    LOOPBACK,
    STOP_TIMEOUT_SECONDS,
    ServiceError,
    ServiceNotRunningError,
    find_running,
    port_in_use,
    service_status,
    start_service,
    stop_service,
)
from irisk_context_rag.service.setup import (
    QDRANT_VERSION,
    QdrantSetupError,
    binary_intact,
    install_qdrant,
    this_machine_asset,
)
from irisk_context_rag.sync.folders import COMMAND as SYNC_COMMAND
from irisk_context_rag.sync.folders import (
    FolderPlan,
    Hold,
    former_folder,
    outermost_folders,
    plan_folder,
    run_prune,
    run_sync,
    unlisted_documents,
)
from irisk_context_rag.sync.schedule import ScheduledRun, SyncSchedule

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

_PREVIEW_LENGTH = 100

app = typer.Typer(
    name="irisk-rag",
    no_args_is_help=True,
    add_completion=False,
    # Typer's default crash report prints local variables, which could hold document text.
    pretty_exceptions_enable=False,
)
config_app = typer.Typer(help="Inspect the configuration.", no_args_is_help=True)
app.add_typer(config_app, name="config")
sources_app = typer.Typer(
    help="List or remove indexed documents. Only you run these: search and MCP can't.",
    no_args_is_help=True,
)
app.add_typer(sources_app, name="sources")
setup_app = typer.Typer(
    help="Download what the tool needs. Each command says what it writes, and where.",
    no_args_is_help=True,
)
app.add_typer(setup_app, name="setup")


def _show_version(requested: bool) -> None:
    if requested:
        typer.echo(f"irisk-rag {version('irisk-context-rag')}")
        raise typer.Exit()


def _exit_for_config_error(exc: ConfigError) -> NoReturn:
    typer.echo(f"{exc.message}.", err=True)
    if isinstance(exc, ConfigNotFoundError):
        typer.echo("Copy config.example.toml there and edit it. Nothing was created.", err=True)
    for problem in exc.problems:
        typer.echo(f"  - {problem}", err=True)
    raise typer.Exit(code=1)


def _load_config_or_exit(file: Path | None = None) -> tuple[Path, AppConfig]:
    try:
        path = file if file is not None else config_path()
        return path, load_config(path)
    except ConfigError as exc:
        _exit_for_config_error(exc)


def _model_set(embedding: EmbeddingConfig) -> ModelSet:
    return ModelSet(dense=embedding.dense_model, sparse=embedding.sparse_model)


def _token_counter(config: AppConfig) -> TokenCounter | None:
    """Return the dense model's token counter, or None if the models aren't set up."""
    try:
        return load_tokenizer(models_dir(), _model_set(config.embedding)).count
    except ModelsNotReadyError:
        return None


def _printable(text: str) -> str:
    """Stop a crafted file name from sending control codes to the terminal."""
    return "".join(char if char.isprintable() else "?" for char in text)


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _location(chunk: Chunk) -> str:
    if chunk.start_line is not None:
        return f"lines {chunk.start_line}-{chunk.end_line}"
    if chunk.page is None:
        return "no page or line numbers"
    if chunk.page == chunk.end_page:
        return f"page {chunk.page}"
    return f"pages {chunk.page}-{chunk.end_page}"


def _print_chunk(chunk: Chunk, exact_tokens: bool) -> None:
    section = " > ".join(chunk.section_path) or "(no heading)"
    tokens = f"{chunk.token_count} tokens" if exact_tokens else f"about {chunk.token_count} tokens"
    typer.echo(
        f"  [{chunk.ordinal + 1}] {_location(chunk)}, {tokens}, section: {_printable(section)}"
    )
    if chunk.identifiers:
        typer.echo(f"      identifiers: {_printable(', '.join(chunk.identifiers))}")
    preview = " ".join(chunk.text.split())
    if len(preview) > _PREVIEW_LENGTH:
        preview = f"{preview[:_PREVIEW_LENGTH]}..."
    typer.echo(f"      {_printable(preview)}")


def _show_chunks(
    resolution: Resolution,
    connector: SourceConnector,
    scope: ProjectScope,
    config: AppConfig,
) -> bool:
    """Print each accepted document's chunks, and return whether any document produced some."""
    count_tokens = _token_counter(config)
    exact_tokens = count_tokens is not None
    if count_tokens is None:
        count_tokens = estimate_tokens
        typer.echo(
            "\nToken counts are estimates, because the embedding models aren't set up. "
            "For exact counts, run: irisk-rag setup models"
        )
    failures: list[tuple[str, str]] = []
    any_chunks = False
    for item in resolution.accepted:
        name = _printable(item.display_path)
        try:
            prepared = prepare_chunks(
                item, connector, scope, config.limits.parse_timeout_seconds, count_tokens
            )
        except (SourceRefusedError, ParseError) as exc:
            failures.append((name, str(exc)))
            continue
        if not prepared.chunks:
            failures.append((name, "no text found"))
            continue
        any_chunks = True
        typer.echo(f"\n{name}: {len(prepared.chunks)} chunk(s)")
        for warning in prepared.warnings:
            typer.echo(f"  Warning: {warning}")
        for chunk in prepared.chunks:
            _print_chunk(chunk, exact_tokens)
    if failures:
        typer.echo(f"\nCouldn't chunk ({len(failures)}):")
        for name, reason in failures:
            typer.echo(f"  {name}: {reason}")
    return any_chunks


@app.callback()
def main(
    _version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_show_version, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    """Local-first project memory for AI coding agents."""


@app.command()
def doctor() -> None:
    """Check this machine and the config. Read-only: changes nothing."""
    checks = run_checks()
    for check in checks:
        typer.echo(f"[{check.status:<4}] {check.name}: {check.detail}")
    if any(check.status == "fail" for check in checks):
        raise typer.Exit(code=1)


def _usage_error(message: str) -> NoReturn:
    typer.echo(f"{message} Nothing was read or written.", err=True)
    raise typer.Exit(code=2)


_PROJECT_HELP = "Project ID from the config. Without it, the config's default_project."


def _project_or_exit(config: AppConfig, project: str | None) -> str:
    """The project named, or the config's default_project."""
    try:
        return config.resolve_project(project)
    except ConfigError as exc:
        _usage_error(f"{exc.message}.")


@app.command()
def ingest(
    project: Annotated[
        str | None, typer.Option("--project", help=_PROJECT_HELP, show_default=False)
    ] = None,
    source: Annotated[
        str | None,
        typer.Argument(help="A local file or folder, or a SharePoint URL.", show_default=False),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Report what would be accepted, without reading content."),
    ] = False,
    show_chunks: Annotated[
        bool,
        typer.Option("--show-chunks", help="With --dry-run, read accepted files and show chunks."),
    ] = False,
    refresh: Annotated[
        bool,
        typer.Option(
            "--refresh", help="Check every source already indexed in the project, instead of one."
        ),
    ] = False,
    tags: Annotated[
        list[str] | None,
        typer.Option(
            "--tag",
            help="Tag the documents, for search filters. Repeat it for more tags. They replace "
            "tags given before; without --tag, documents keep theirs.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Index approved documents, skipping any already indexed and unchanged."""
    if refresh:
        if source is not None or dry_run or show_chunks or tags:
            _usage_error(
                "--refresh checks every source already indexed, so it takes no path or URL, "
                "and no --tag, --dry-run or --show-chunks."
            )
    elif source is None:
        _usage_error("Give a file, folder or SharePoint URL to ingest, or use --refresh.")
    if show_chunks and not dry_run:
        _usage_error("--show-chunks works only with --dry-run.")
    if dry_run and tags:
        _usage_error("--tag applies only when indexing, not with --dry-run.")
    if tags:
        try:
            tags = [check_tag(tag) for tag in tags]
        except ValueError as exc:
            _usage_error(f"--tag: {exc}.")

    _, config = _load_config_or_exit()
    project = _project_or_exit(config, project)
    if dry_run:
        assert source is not None
        _dry_run(source, project, show_chunks, config)
    else:
        _index(source, project, tags or None, config)  # None keeps the tags documents have.


def _dry_run(source: str, project: str, show_chunks: bool, config: AppConfig) -> None:
    try:
        scope = config.scope_for(project)
        connector = connector_for(source)
        resolution = connector.resolve(source, scope)
    except (ConfigError, UnsupportedSourceError, ConnectorNotEnabledError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None

    if show_chunks:
        typer.echo(
            f"Dry run for project '{project}'. "
            "Accepted files were read to show their chunks, and nothing was written."
        )
    else:
        typer.echo(f"Dry run for project '{project}'. No content was read and nothing was written.")
    _print_accepted(resolution)
    _print_refused(resolution)
    if not resolution.accepted and not resolution.refused:
        typer.echo("\nNo files found.")
    if not resolution.accepted:
        raise typer.Exit(code=1)
    if show_chunks and not _show_chunks(resolution, connector, scope, config):
        raise typer.Exit(code=1)


def _print_accepted(resolution: Resolution) -> None:
    if resolution.accepted:
        typer.echo(f"\nAccepted ({len(resolution.accepted)}):")
        for item in resolution.accepted:
            typer.echo(f"  {_printable(item.display_path)} ({_format_size(item.size_bytes)})")


def _print_refused(resolution: Resolution) -> None:
    if resolution.refused:
        typer.echo(f"\nRefused ({len(resolution.refused)}):")
        for refused in resolution.refused:
            typer.echo(f"  {_printable(refused.display_path)}: {refused.reason}")


def _open_writer_or_exit(paths: ServicePaths, nothing_done: str) -> "QdrantClient":
    """Connect with the read-write key, or exit if the service isn't running. Never starts it."""
    try:
        return open_writer(paths)
    except (ServiceNotRunningError, KeysMissingError) as exc:
        typer.echo(f"{exc}.\n{nothing_done}", err=True)
        raise typer.Exit(code=1) from None


def _report_result(project: str) -> Callable[[DocumentResult], None]:
    def report(result: DocumentResult) -> None:
        name = _printable(result.display_path)
        outcome = result.outcome
        if outcome == Outcome.INDEXED:
            typer.echo(f"  indexed    {name}: {result.chunks} chunk(s)")
            for warning in result.warnings:
                typer.echo(f"             Warning: {warning}")
        elif outcome == Outcome.UNCHANGED:
            typer.echo(f"  unchanged  {name}")
        elif outcome == Outcome.DETAILS_UPDATED:
            typer.echo(f"  updated    {name}: same content, new path, date, tags or link")
        elif outcome == Outcome.REMOVED:
            typer.echo(f"  removed    {name}: {result.reason}")
        elif outcome == Outcome.FAILED:
            typer.echo(f"  failed     {name}: {result.reason}")
            if result.previous_status == COMPLETE:
                typer.echo("             The version indexed earlier stays searchable.")
            elif result.previous_status is not None:
                typer.echo(
                    "             An earlier run didn't finish indexing it, so search may show "
                    "parts of two versions until it's indexed or removed."
                )
        else:
            typer.echo(f"  missing    {name}: {result.reason}. It stays indexed until removed:")
            typer.echo(
                f"             irisk-rag sources remove {result.document_id} --project {project}"
            )

    return report


def _summary(counts: RunCounts, refused: int) -> str:
    parts = [
        f"{counts.indexed} indexed",
        f"{counts.unchanged} unchanged",
        *([f"{counts.details_updated} updated"] if counts.details_updated else []),
        *([f"{counts.removed} removed"] if counts.removed else []),
        f"{counts.failed} failed",
        *([f"{counts.missing} missing"] if counts.missing else []),
        *([f"{refused} refused"] if refused else []),
    ]
    return f"Done: {', '.join(parts)}."


def _recorded_documents(paths: ServicePaths, collection: str, project: str) -> int:
    try:
        manifest = open_manifest_read_only(paths.state)
        if manifest is None:
            return 0
        try:
            return len(manifest.documents(collection, project))
        finally:
            manifest.close()
    except ManifestError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None


def _index(source: str | None, project: str, tags: list[str] | None, config: AppConfig) -> None:
    """Index a source or, with no source, check everything the project has indexed."""
    try:
        scope = config.scope_for(project)
        connector = connector_for(source) if source is not None else None
    except (ConfigError, UnsupportedSourceError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    paths = _service_paths()
    models = _model_set(config.embedding)
    collection = collection_name(models)

    # Checked before any document is read. Ingest never starts the service: Gino decides that.
    client = _open_writer_or_exit(paths, "Nothing was read or written.")
    try:
        try:
            check_ready(models_dir(), models)
            resolution = None
            if connector is not None and source is not None:
                resolution = connector.resolve(source, scope)
        except (ModelsNotReadyError, ConnectorNotEnabledError) as exc:
            typer.echo(f"{exc}. Nothing was read or written.", err=True)
            raise typer.Exit(code=1) from None
        if resolution is not None and not resolution.accepted:
            _print_refused(resolution)
            typer.echo("\nNo file was accepted, so nothing was indexed.")
            raise typer.Exit(code=1)
        if resolution is None and not _recorded_documents(paths, collection, project):
            typer.echo(f"Nothing is indexed in project '{project}', so there's nothing to check.")
            return
        locked = _LockedRun(client, paths, scope, models, collection, config)
        run = locked.execute(connector, resolution, tags)
        counts = run.counts
    finally:
        client.close()

    if resolution is not None:
        _print_refused(resolution)
    refused = len(resolution.refused) if resolution is not None else 0
    typer.echo(f"\n{_summary(counts, refused)}")
    _print_run_report(run)
    if counts.failed:
        raise typer.Exit(code=1)


_RERUN = "Running the same command again finishes the job: documents already indexed are skipped."


@dataclass(frozen=True)
class _RunReport:
    counts: RunCounts
    chunks: int  # Embedded and stored in this run.
    seconds: float  # From the first document to the last, after the models loaded.


def _peak_memory_bytes() -> int:
    """The most memory this process has used so far."""
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024  # Linux reports kilobytes.


def _duration(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {rest} s" if minutes else f"{seconds:.1f} s"


def _print_run_report(run: "_RunReport") -> None:
    rate = f", {run.chunks / run.seconds:.1f} chunks a second" if run.chunks and run.seconds else ""
    typer.echo(
        f"Indexing took {_duration(run.seconds)} for {run.chunks} chunk(s){rate}. "
        f"Peak memory of this command: {_format_size(_peak_memory_bytes())}."
    )


@dataclass(frozen=True)
class _LockedRun:
    client: "QdrantClient"
    paths: ServicePaths
    scope: ProjectScope
    models: ModelSet
    collection: str
    config: AppConfig

    def execute(
        self,
        connector: SourceConnector | None,
        resolution: Resolution | None,
        tags: list[str] | None,
    ) -> "_RunReport":
        """Hold the ingest lock while indexing the accepted files, or refreshing with no files."""
        project = self.scope.project_id
        try:
            with IngestLock(self.paths.state):
                typer.echo(f"Indexing into project '{project}'. Loading the embedding models...")
                embedder = load_embedder(models_dir(), self.models)
                writer = IndexWriter(self.client)
                if writer.ensure_collection(self.collection, self.models, embedder.dimensions):
                    typer.echo(f"Created the collection {self.collection} in Qdrant.")
                manifest = open_manifest(self.paths.state)
                try:
                    target = IndexTarget(
                        writer,
                        manifest,
                        self.collection,
                        self.models,
                        embedder,
                        self.config.limits.parse_timeout_seconds,
                    )
                    project_tags = self.config.projects[project].tags
                    report = _report_result(project)
                    chunks: list[int] = []

                    def counted(result: DocumentResult) -> None:
                        if result.outcome == Outcome.INDEXED:
                            chunks.append(result.chunks)
                        report(result)

                    start = time.monotonic()
                    if resolution is None:
                        counts = run_refresh(self.scope, target, project_tags, counted)
                    else:
                        assert connector is not None
                        counts = run_ingest(
                            resolution.accepted, connector, self.scope, target, project_tags,
                            tags, counted,
                        )
                    return _RunReport(counts, sum(chunks), time.monotonic() - start)
                finally:
                    manifest.close()
        except (LockBusyError, ModelsNotReadyError, IndexMismatchError) as exc:
            typer.echo(f"{exc}. Nothing was indexed.", err=True)
            raise typer.Exit(code=1) from None
        except (IndexWriteError, ManifestError) as exc:
            typer.echo(
                f"{exc}.\nThe run stopped. {_RERUN} To check the service: irisk-rag status",
                err=True,
            )
            raise typer.Exit(code=1) from None
        except KeyboardInterrupt:
            typer.echo(f"\nStopped. {_RERUN}", err=True)
            raise typer.Exit(code=130) from None


@app.command()
def sync(
    project: Annotated[
        str | None,
        typer.Option(
            "--project",
            help="Project ID from the config. Without it, every project with synced folders.",
            show_default=False,
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run", help="Report what a sync would index and remove, without reading content."
        ),
    ] = False,
) -> None:
    """Bring the index in step with the folders the OneDrive app syncs from SharePoint: index new
    and changed files, and remove those deleted there. It only reads the folders."""
    _, config = _load_config_or_exit()
    scopes = _synced_projects(config, project)
    if dry_run:
        _sync_dry_run(scopes, config)
    else:
        _sync(scopes, config)


def _synced_projects(config: AppConfig, project: str | None) -> list[ProjectScope]:
    if project is not None:
        try:
            scope = config.scope_for(project)
        except ConfigError as exc:
            typer.echo(f"{exc}\nNothing was read or written.", err=True)
            raise typer.Exit(code=1) from None
        if not scope.synced_folders:
            typer.echo(
                f"Project '{project}' has no synced_folders in the config. "
                "Nothing was read or written.",
                err=True,
            )
            raise typer.Exit(code=1)
        return [scope]
    scopes = [
        config.scope_for(name)
        for name in sorted(config.projects)
        if config.projects[name].synced_folders
    ]
    if not scopes:
        typer.echo(
            "No project has synced_folders in the config. Nothing was read or written.", err=True
        )
        raise typer.Exit(code=1)
    return scopes


def _print_folder(plan: FolderPlan, project: str, *, dry_run: bool) -> None:
    typer.echo(f"\nFolder: {_printable(str(plan.folder.local))}")
    if plan.hold == Hold.NOT_FOUND:
        effect = (
            "A sync would index or remove nothing" if dry_run else "Nothing was indexed or removed"
        )
        typer.echo(
            f"  Not found. {effect} from it. Check that the OneDrive app is running, "
            "signed in and still syncing it."
        )
    elif plan.hold == Hold.NO_FILES:
        effect = "a sync would remove nothing" if dry_run else "nothing was removed"
        typer.echo(
            f"  It has no file to index, while {plan.indexed} document(s) from it are indexed, "
            f"so {effect}. The OneDrive app may be signed out or still loading the folder. If the "
            "files really were deleted in SharePoint, remove their documents one by one with:\n"
            f"  irisk-rag sources remove <document-id> --project {project}"
        )


def _print_plan_preview(plan: FolderPlan) -> None:
    """What a sync would do, for --dry-run. New files are listed; known ones are only counted."""
    accepted = len(plan.resolution.accepted)
    typer.echo(f"  Accepted: {accepted} file(s), {len(plan.new)} of them not indexed yet")
    for item in plan.new:
        typer.echo(f"    {_printable(item.display_path)} ({_format_size(item.size_bytes)})")
    if accepted - len(plan.new):
        typer.echo(
            f"  Already indexed: {accepted - len(plan.new)}, checked for changes when syncing"
        )
    if plan.gone:
        typer.echo(f"  Would remove ({len(plan.gone)}):")
        for record in plan.gone:
            typer.echo(f"    {_printable(record.display_path)}: no longer in the folder")
    if plan.not_accepted:
        typer.echo(f"  Would stay indexed, though no longer accepted ({len(plan.not_accepted)}):")
        for record, reason in plan.not_accepted:
            typer.echo(f"    {_printable(record.display_path)}: {reason}")


def _note_unlisted(scope: ProjectScope, records: list[DocumentRecord]) -> None:
    unlisted = unlisted_documents(scope, records)
    if unlisted:
        project = scope.project_id
        typer.echo(
            f"Note: {len(unlisted)} document(s) in project '{project}' came from a synced folder "
            "that's no longer in the config, and a sync leaves them. To remove them:\n"
            f"  irisk-rag sources prune --project {project}"
        )


def _print_refused_in(plans: list[FolderPlan]) -> int:
    refused = [source for plan in plans for source in plan.resolution.refused]
    _print_refused(Resolution(refused=tuple(refused)))
    return len(refused)


def _sync_dry_run(scopes: list[ProjectScope], config: AppConfig) -> None:
    collection = collection_name(_model_set(config.embedding))
    manifest = _read_manifest_or_exit(_service_paths())
    try:
        for scope in scopes:
            project = scope.project_id
            records = manifest.documents(collection, project) if manifest is not None else []
            typer.echo(
                f"Dry run for project '{project}'. No content was read and nothing was written."
            )
            plans = [plan_folder(folder, scope, records) for folder in outermost_folders(scope)]
            for plan in plans:
                _print_folder(plan, project, dry_run=True)
                if plan.hold is None:
                    _print_plan_preview(plan)
            _print_refused_in(plans)
            _note_unlisted(scope, records)
            typer.echo("")
    except ManifestError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    finally:
        if manifest is not None:
            manifest.close()


def _sync(scopes: list[ProjectScope], config: AppConfig) -> None:
    paths = _service_paths()
    models = _model_set(config.embedding)
    # Checked before any document is read. Sync never starts the service: Gino decides that.
    client = _open_writer_or_exit(paths, "Nothing was read or written.")
    try:
        try:
            check_ready(models_dir(), models)
        except ModelsNotReadyError as exc:
            typer.echo(f"{exc}. Nothing was read or written.", err=True)
            raise typer.Exit(code=1) from None
        needs_attention = _LockedSync(client, paths, models, config).execute(scopes)
    finally:
        client.close()
    if needs_attention:
        raise typer.Exit(code=1)


@dataclass(frozen=True)
class _LockedSync:
    client: "QdrantClient"
    paths: ServicePaths
    models: ModelSet
    config: AppConfig

    def execute(self, scopes: list[ProjectScope]) -> bool:
        """Sync each project while holding the ingest lock. Return whether anything failed or a
        folder was held back, so the exit code can say so."""
        collection = collection_name(self.models)
        try:
            with IngestLock(self.paths.state):
                typer.echo("Syncing. Loading the embedding models...")
                embedder = load_embedder(models_dir(), self.models)
                writer = IndexWriter(self.client)
                if writer.ensure_collection(collection, self.models, embedder.dimensions):
                    typer.echo(f"Created the collection {collection} in Qdrant.")
                manifest = open_manifest(self.paths.state)
                try:
                    target = IndexTarget(
                        writer,
                        manifest,
                        collection,
                        self.models,
                        embedder,
                        self.config.limits.parse_timeout_seconds,
                    )
                    attention = False
                    for scope in scopes:
                        attention |= self._sync_project(scope, target)
                    return attention
                finally:
                    manifest.close()
        except (LockBusyError, ModelsNotReadyError, IndexMismatchError) as exc:
            typer.echo(f"{exc}. Nothing was synced.", err=True)
            raise typer.Exit(code=1) from None
        except (IndexWriteError, ManifestError) as exc:
            typer.echo(
                f"{exc}.\nThe sync stopped. Running it again finishes the job: documents already "
                "indexed are skipped. To check the service: irisk-rag status",
                err=True,
            )
            raise typer.Exit(code=1) from None
        except KeyboardInterrupt:
            typer.echo("\nStopped. Running the sync again finishes the job.", err=True)
            raise typer.Exit(code=130) from None

    def _sync_project(self, scope: ProjectScope, target: IndexTarget) -> bool:
        project = scope.project_id
        records = target.manifest.documents(target.collection, project)
        plans = [plan_folder(folder, scope, records) for folder in outermost_folders(scope)]
        typer.echo(f"\nProject '{project}': {len(plans)} synced folder(s).")
        report = _report_result(project)
        chunks: list[int] = []

        def counted(result: DocumentResult) -> None:
            if result.outcome == Outcome.INDEXED:
                chunks.append(result.chunks)
            report(result)

        def heading(plan: FolderPlan) -> None:
            _print_folder(plan, project, dry_run=False)

        start = time.monotonic()
        counts = run_sync(
            plans, scope, target, self.config.projects[project].tags, counted, heading
        )
        elapsed = time.monotonic() - start
        refused = _print_refused_in(plans)
        typer.echo(f"\n{_summary(counts, refused)}")
        _print_run_report(_RunReport(counts, sum(chunks), elapsed))
        # The sync never touches these, so the records read before it still name them.
        _note_unlisted(scope, records)
        return bool(counts.failed) or any(plan.hold is not None for plan in plans)


_NOTHING_SEARCHED = "Nothing was searched."


def _open_reader_or_exit(paths: ServicePaths) -> "QdrantClient":
    """Connect with the read-only key, or exit if the service isn't running. Never starts it."""
    try:
        return open_reader(paths)
    except (ServiceNotRunningError, KeysMissingError) as exc:
        typer.echo(f"{exc}.\n{_NOTHING_SEARCHED}", err=True)
        raise typer.Exit(code=1) from None


def _configured_project(config: AppConfig, project: str) -> None:
    try:
        config.scope_for(project)
    except ConfigError as exc:
        typer.echo(f"{exc}\n{_NOTHING_SEARCHED}", err=True)
        raise typer.Exit(code=1) from None


def _document_paths_or_exit(paths: ServicePaths, collection: str, project: str) -> list[str]:
    try:
        return document_paths(paths.state, collection, project)
    except ManifestError as exc:
        typer.echo(f"{exc}.\n{_NOTHING_SEARCHED}", err=True)
        raise typer.Exit(code=1) from None


def _search_target(
    client: "QdrantClient", paths: ServicePaths, models: ModelSet, project: str
) -> SearchTarget:
    try:
        return search_target(client, paths.state, collection_name(models), models.dense, project)
    except ManifestError as exc:
        typer.echo(f"{exc}.\n{_NOTHING_SEARCHED}", err=True)
        raise typer.Exit(code=1) from None


def _evidence_location(location: Location) -> str:
    parts = []
    if location.section:
        parts.append(f"section {location.section}")
    if location.start_line is not None:
        parts.append(f"lines {location.start_line}-{location.end_line}")
    elif location.page is not None:
        if location.end_page not in (None, location.page):
            parts.append(f"pages {location.page}-{location.end_page}")
        else:
            parts.append(f"page {location.page}")
    return f", {', '.join(parts)}" if parts else ""


def _print_evidence(evidence: Evidence) -> None:
    """Print evidence for a person. Document text can hold anything, so control codes are
    replaced. --json gives agents the same evidence, escaped by JSON."""
    project = _printable(evidence.project)
    if evidence.query is not None:
        found = len(evidence.results)
        typer.echo(f"Project '{project}': {found} result(s) for: {_printable(evidence.query)}")
        for name, value in evidence.filters.items():
            shown = ", ".join(value) if isinstance(value, list) else value
            typer.echo(f"  filter {name}: {_printable(shown)}")
        if evidence.query_identifiers:
            typer.echo(f"  identifiers in the query: {', '.join(evidence.query_identifiers)}")
    typer.echo(evidence.trust)
    for result in evidence.results:
        where = _evidence_location(result.location)
        typer.echo(f"\n[{result.citation}] {_printable(result.source.path)}{_printable(where)}")
        details = [f"chunk {result.chunk_id}"]
        if result.score is not None:
            details.append(f"score {result.score}")
        if result.matched_identifiers:
            details.append(f"matched {', '.join(result.matched_identifiers)}")
        if result.also_in:  # The dates show why this copy was the one shown (D28).
            details.append(f"modified {result.source.modified_at or 'unknown'}")
        typer.echo(f"    {_printable('; '.join(details))}")
        if result.source.url:
            typer.echo(f"    open in SharePoint: {_printable(result.source.url)}")
        for copy in result.also_in:
            typer.echo(
                f"    also in {_printable(copy.source.path)}, nearly the same text; "
                f"modified {_printable(copy.source.modified_at or 'unknown')}; "
                f"chunk {copy.chunk_id}"
            )
        for line in result.text.splitlines():
            typer.echo(f"    | {_printable(line)}")
        if result.text_truncated:
            typer.echo(
                f"    (cut to fit; the whole chunk: irisk-rag show {result.chunk_id} "
                f"--project {project})"
            )
    if evidence.query is not None and not evidence.results:
        typer.echo("\nNo results.")
    if evidence.truncated:
        typer.echo("\nSome text was left out to keep the response within its size limit.")


def _qdrant_failure(exc: Exception) -> NoReturn:
    # Only the error's type and status: Qdrant's message could quote document text.
    status = getattr(exc, "status_code", None)
    detail = f"{type(exc).__name__}, status {status}" if status else type(exc).__name__
    typer.echo(f"Qdrant couldn't answer ({detail}). {_NOTHING_SEARCHED}", err=True)
    raise typer.Exit(code=1)


@app.command("search")
def search_command(
    query: Annotated[
        str, typer.Argument(help="What to look for, in words or exact names.", show_default=False)
    ],
    project: Annotated[
        str | None, typer.Option("--project", help=_PROJECT_HELP, show_default=False)
    ] = None,
    ids: Annotated[
        list[str] | None,
        typer.Option(
            "--id",
            help="Only chunks holding this exact identifier, such as RetryJob. "
            "Repeat it to allow any of several.",
            show_default=False,
        ),
    ] = None,
    file_types: Annotated[
        list[str] | None,
        typer.Option(
            "--file-type",
            help="Only md, txt, pdf or docx. Repeat it for several.",
            show_default=False,
        ),
    ] = None,
    tags: Annotated[
        list[str] | None,
        typer.Option(
            "--tag",
            help="Only documents with this tag. Repeat it to allow any of several.",
            show_default=False,
        ),
    ] = None,
    path_prefixes: Annotated[
        list[str] | None,
        typer.Option(
            "--path-prefix",
            help="Only documents under this folder or path, as search results show paths, "
            "such as docs/architecture.",
            show_default=False,
        ),
    ] = None,
    modified_after: Annotated[
        str | None,
        typer.Option(
            "--modified-after",
            help="Only documents modified on or after this UTC date, such as 2026-01-31.",
            show_default=False,
        ),
    ] = None,
    top_k: Annotated[
        int, typer.Option("--top-k", help="How many results, from 1 to 20.")
    ] = DEFAULT_LIMITS.default_results,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the evidence as JSON, for agents.")
    ] = False,
) -> None:
    """Search a project's indexed documents. Read-only: it never changes the index."""
    try:
        query = check_query(query)
        top_k = check_top_k(top_k)
        filters = make_filters(
            identifiers=ids or (),
            file_types=file_types or (),
            tags=tags or (),
            path_prefixes=path_prefixes or (),
            modified_after=modified_after,
        )
    except SearchInputError as exc:
        typer.echo(f"{exc}. {_NOTHING_SEARCHED}", err=True)
        raise typer.Exit(code=2) from None

    _, config = _load_config_or_exit()
    project = _project_or_exit(config, project)
    _configured_project(config, project)
    paths = _service_paths()
    models = _model_set(config.embedding)
    client = _open_reader_or_exit(paths)  # Before loading the models, which takes a moment.
    try:
        try:
            embedder = load_embedder(models_dir(), models)
        except ModelsNotReadyError as exc:
            typer.echo(f"{exc}. {_NOTHING_SEARCHED}", err=True)
            raise typer.Exit(code=1) from None
        target = _search_target(client, paths, models, project)
        try:
            evidence = run_search(target, embedder, project, query, filters, top_k)
        except _qdrant_errors() as exc:
            _qdrant_failure(exc)
    finally:
        client.close()
    if as_json:
        typer.echo(evidence.model_dump_json(indent=2))
    else:
        _print_evidence(evidence)


@app.command()
def show(
    chunk_id: Annotated[str, typer.Argument(help="A chunk ID from search results.")],
    project: Annotated[
        str | None, typer.Option("--project", help=_PROJECT_HELP, show_default=False)
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the evidence as JSON, for agents.")
    ] = False,
) -> None:
    """Show one indexed chunk in full. It reads the index, never the file."""
    try:
        chunk_id = check_chunk_id(chunk_id)
    except SearchInputError as exc:
        typer.echo(f"{exc}. {_NOTHING_SEARCHED}", err=True)
        raise typer.Exit(code=2) from None
    _, config = _load_config_or_exit()
    project = _project_or_exit(config, project)
    _configured_project(config, project)
    paths = _service_paths()
    models = _model_set(config.embedding)
    client = _open_reader_or_exit(paths)
    try:
        target = _search_target(client, paths, models, project)
        try:
            evidence = show_chunk(target, project, chunk_id)
        except _qdrant_errors() as exc:
            _qdrant_failure(exc)
    finally:
        client.close()
    if evidence is None:
        typer.echo(f"No chunk with ID {chunk_id} in project '{project}'.", err=True)
        raise typer.Exit(code=1)
    if as_json:
        typer.echo(evidence.model_dump_json(indent=2))
    else:
        _print_evidence(evidence)


def _spread_text(spread: Spread | None) -> str:
    if spread is None:
        return "none"
    return (
        f"lowest {spread.lowest:.2f}, median {spread.median:.2f}, highest {spread.highest:.2f}"
    )


def _rate(hits: int, total: int) -> str:
    return f"{hits / total:.2f} ({hits} of {total})" if total else "none answerable"


def _print_question(result: QuestionResult) -> None:
    def top(similarity: float | None) -> str:
        if not result.paths:
            return "no results"
        shown = f"{similarity:.2f}" if similarity is not None else "unknown"
        return f"top result {_printable(result.paths[0])}, similarity {shown}"

    label = f"  Q{result.number:<3}"
    if result.answerable and result.rank is not None:
        similarity = result.relevant_similarity
        shown = f"{similarity:.2f}" if similarity is not None else "unknown"
        found = _printable(result.paths[result.rank - 1])
        line = f"{label} rank {result.rank:<2}  similarity {shown}  {found}"
    elif result.answerable:
        line = f"{label} not in the top {RANKS_CHECKED}: {top(result.top_similarity)}"
    else:
        line = f"{label} no answer expected: {top(result.top_similarity)}"
    if result.copy_rank is not None:
        line += f"; rank {result.copy_rank} lists an expected document as a copy"
    if result.near_duplicates:
        line += f"; {result.near_duplicates} near-duplicate(s) in the top {HIT_AT}"
    typer.echo(line)


def _print_summary(summary: Summary, index: IndexInfo) -> None:
    typer.echo("\nSummary. Numbers only, with no questions, paths or document text:")
    typer.echo(f"  model: {index.embedding_model}")
    typer.echo(f"  index: {index.documents} document(s), {index.chunks} chunk(s)")
    typer.echo(f"  questions: {summary.questions}, {summary.answerable} with an expected answer")
    typer.echo(f"  hit rate at 1: {_rate(summary.hits_at_1, summary.answerable)}")
    typer.echo(f"  hit rate at {HIT_AT}: {_rate(summary.hits_at_5, summary.answerable)}")
    typer.echo(f"  mean reciprocal rank, top {RANKS_CHECKED}: {summary.mean_reciprocal_rank:.2f}")
    typer.echo(
        f"  near-duplicates in the top {HIT_AT}: {summary.near_duplicates}, "
        f"in {summary.questions_with_near_duplicates} of {summary.questions} question(s)"
    )
    typer.echo(f"  similarity, first expected result: {_spread_text(summary.relevant_similarity)}")
    typer.echo(f"  similarity, wrong top result: {_spread_text(summary.wrong_top_similarity)}")
    typer.echo(
        "  similarity, top result with no answer expected: "
        f"{_spread_text(summary.unanswerable_top_similarity)}"
    )
    times = summary.search_ms
    typer.echo(
        f"  search time with the models loaded: median {times.median:.0f} ms, "
        f"slowest {times.highest:.0f} ms"
    )


@app.command()
def evaluate(
    project: Annotated[
        str | None, typer.Option("--project", help=_PROJECT_HELP, show_default=False)
    ] = None,
    questions_file: Annotated[
        Path | None,
        typer.Option(
            "--questions",
            help="The question file. Defaults to eval/<project>.toml in the home folder.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Measure search quality on your own questions. Read-only, like search."""
    _, config = _load_config_or_exit()
    project = _project_or_exit(config, project)
    _configured_project(config, project)
    paths = _service_paths()
    path = questions_file or questions_path(paths.home, project)
    try:
        questions = load_questions(path)
    except EvaluationError as exc:
        typer.echo(f"{_printable(str(exc))}.", err=True)
        for problem in exc.problems:
            typer.echo(f"  - {_printable(problem)}", err=True)
        if not path.exists():
            typer.echo(
                "Copy eval.example.toml from the repo to that path, then write your questions.",
                err=True,
            )
        raise typer.Exit(code=1) from None

    models = _model_set(config.embedding)
    client = _open_reader_or_exit(paths)
    try:
        try:
            embedder = load_embedder(models_dir(), models)
        except ModelsNotReadyError as exc:
            typer.echo(f"{exc}. {_NOTHING_SEARCHED}", err=True)
            raise typer.Exit(code=1) from None
        target = _search_target(client, paths, models, project)
        indexed = _document_paths_or_exit(paths, target.collection, project)
        typer.echo(
            f"Evaluating project '{project}' with {models.dense}, "
            f"{len(questions)} question(s) from {path}"
        )
        for number, item in unmatched_expectations(questions, indexed):
            typer.echo(
                f'  Q{number:<3} warning: expect "{_printable(item)}" matches no indexed '
                f"document. Compare it with: irisk-rag sources list --project {project}"
            )
        try:
            results = evaluate_questions(target, embedder, project, questions)
            index = target.index_info(project, client.collection_exists(target.collection))
        except _qdrant_errors() as exc:
            _qdrant_failure(exc)
    finally:
        client.close()
    for result in results:
        _print_question(result)
    _print_summary(summarize(results), index)


def _qdrant_errors() -> tuple[type[Exception], ...]:
    from qdrant_client.http.exceptions import ApiException

    return (ApiException,)


def _configured_models() -> tuple[ModelSet, Path]:
    """Return the configured models, or the defaults if there's no config yet, and their folder."""
    try:
        folder = models_dir()
        embedding = load_config(config_path()).embedding
    except ConfigNotFoundError:
        embedding = EmbeddingConfig()
    except ConfigError as exc:
        _exit_for_config_error(exc)
    return _model_set(embedding), folder


@setup_app.command("models")
def setup_models(
    source: Annotated[
        Path | None,
        typer.Option(
            "--from",
            help="Copy them from a models folder that this command filled on another computer, "
            "instead of downloading. For a computer that can't reach Hugging Face.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Download the embedding models into the home folder, or copy them with --from."""
    models, folder = _configured_models()
    nothing = "Nothing was copied." if source is not None else "Nothing was downloaded."
    problems = model_problems(models)
    if problems:
        typer.echo(f"Can't set up these models. {nothing}", err=True)
        for problem in problems:
            typer.echo(f"  - {problem}", err=True)
        raise typer.Exit(code=1)

    again = "copied" if source is not None else "downloaded"
    if read_ready_file(folder) == models:
        try:
            load_embedder(folder, models)
        except ModelsNotReadyError:
            typer.echo(f"The model files are missing or damaged, so they'll be {again} again.")
        else:
            typer.echo(f"Already set up in {folder}. {nothing}")
            return

    try:
        if source is not None:
            shown = _printable(str(source))
            typer.echo(f"Copying from {shown} into {folder}, without the internet:")
            for name in (models.dense, models.sparse):
                typer.echo(f"  {name}")
            install_models_from(source, folder, models)
        else:
            typer.echo(f"Downloading from Hugging Face into {folder}:")
            for name, size_mb in download_sizes_mb(models).items():
                typer.echo(f"  {name}, about {size_mb} MB")
            download_models(folder, models)
    except ModelSetupError as exc:
        typer.echo(f"Setup failed: {_printable(str(exc))}.", err=True)
        raise typer.Exit(code=1) from None
    size = _format_size(folder_size_bytes(folder))
    typer.echo(f"Done: both models load and work without the internet. {size} in {folder}")
    typer.echo(f"To undo, delete that folder: {folder}")


_STALE_RECORD_NOTE = (
    "Removed a run record whose process has ended or is no longer Qdrant. No process was touched."
)


def _service_paths() -> ServicePaths:
    try:
        return ServicePaths(home_dir())
    except ConfigError as exc:
        _exit_for_config_error(exc)


def _service_config() -> ServiceConfig:
    """Return the configured ports, or the defaults if there's no config yet."""
    try:
        return load_config(config_path()).service
    except ConfigNotFoundError:
        return ServiceConfig()
    except ConfigError as exc:
        _exit_for_config_error(exc)


@setup_app.command("qdrant")
def setup_qdrant() -> None:
    """Download the pinned Qdrant binary into the home folder. Needs the internet this once."""
    paths = _service_paths()
    try:
        asset = this_machine_asset()
    except QdrantSetupError as exc:
        typer.echo(f"{exc}. Nothing was downloaded.", err=True)
        raise typer.Exit(code=1) from None

    if binary_intact(paths):
        typer.echo(
            f"Qdrant {QDRANT_VERSION} is already set up in {paths.bin}. Nothing was downloaded."
        )
    elif find_running(paths) is not None:
        typer.echo(
            "Qdrant is running, so its binary can't be replaced. Stop it first with: "
            "irisk-rag stop. Nothing was downloaded.",
            err=True,
        )
        raise typer.Exit(code=1)
    else:
        typer.echo(
            f"Downloading Qdrant {QDRANT_VERSION} for {asset.platform_label}, "
            f"{_format_size(asset.size_bytes)}, from GitHub into {paths.bin}"
        )
        try:
            install_qdrant(paths, asset)
        except QdrantSetupError as exc:
            typer.echo(f"Setup failed: {exc}. Any earlier install is unchanged.", err=True)
            raise typer.Exit(code=1) from None
        size = _format_size(folder_size_bytes(paths.bin))
        typer.echo(f"Done: its SHA-256 matches the pinned value. {size} in {paths.bin}")
        typer.echo(f"To undo, delete that folder: {paths.bin}")
    if ensure_keys(paths.state):
        typer.echo(f"Created the two Qdrant API keys in {paths.state}, readable only by you.")
    typer.echo("Start the service with: irisk-rag start")


@app.command()
def start() -> None:
    """Start the Qdrant service in the background. It runs until: irisk-rag stop."""
    _start_qdrant(_service_paths(), _service_config())


def _start_qdrant(paths: ServicePaths, service: ServiceConfig) -> None:
    """Start Qdrant, or say it's already running. Exits if it can't."""
    try:
        result = start_service(paths, service.qdrant_port, service.qdrant_grpc_port)
    except (ServiceError, OSError) as exc:
        typer.echo(f"Couldn't start: {_printable_lines(str(exc))}", err=True)
        raise typer.Exit(code=1) from None

    if result.cleared_stale:
        typer.echo(_STALE_RECORD_NOTE)
    record = result.record
    if result.already_running:
        typer.echo(
            f"Qdrant is already running (PID {record.pid}, REST port {record.rest_port}), "
            "so it wasn't started again."
        )
        return
    typer.echo(f"Started Qdrant {QDRANT_VERSION} in the background (PID {record.pid}).")
    typer.echo(
        f"  Listening only on this computer ({LOOPBACK}): REST port {record.rest_port}, "
        f"gRPC port {record.grpc_port}"
    )
    typer.echo(f"  Index: {paths.qdrant}")
    typer.echo(f"  Log: {paths.log_file}")
    typer.echo("It keeps running until: irisk-rag stop")


def _printable_lines(text: str) -> str:
    return "\n".join(_printable(line) for line in text.splitlines())


def _print_index_summary(paths: ServicePaths) -> None:
    if paths.qdrant.is_dir():
        size = _format_size(folder_size_bytes(paths.qdrant))
        typer.echo(f"  index: {paths.qdrant}, {size} on disk")
    else:
        typer.echo("  index: not created yet")
    try:
        embedding = load_config(config_path()).embedding
    except ConfigNotFoundError:
        embedding = EmbeddingConfig()
    except ConfigError:
        typer.echo(
            "  embedding model: unknown until the config is fixed: irisk-rag config validate"
        )
        return
    models = _model_set(embedding)
    note = "" if read_ready_file(models_dir()) == models else ", not set up yet"
    typer.echo(f"  embedding model: {models.dense} and {models.sparse}{note}")
    _print_document_counts(paths, models)


def _print_document_counts(paths: ServicePaths, models: ModelSet) -> None:
    """Count documents from the manifest, which needs no service, for the configured models."""
    try:
        manifest = open_manifest_read_only(paths.state)
        if manifest is None:
            typer.echo("  documents: none indexed yet")
            return
        try:
            counts = manifest.document_counts(collection_name(models))
            last = manifest.last_run()
            last_sync = manifest.last_run(SYNC_COMMAND)
        finally:
            manifest.close()
    except ManifestError as exc:
        typer.echo(f"  documents: can't count them. {exc}")
        return
    if not counts:
        typer.echo("  documents: none indexed yet")
    for project, (complete, pending) in counts.items():
        unfinished = f", and {pending} not finished: run the ingest again" if pending else ""
        typer.echo(f"  documents: {complete} in project {project}{unfinished}")
    if last is not None:
        typer.echo(f"  last change: {last.command} in project {last.project_id}, {_run_text(last)}")
    if last_sync is not None:
        counts_text = _summary(last_sync.counts, 0).removeprefix("Done: ").removesuffix(".")
        typer.echo(
            f"  last sync: project {last_sync.project_id}, {_run_text(last_sync)}: {counts_text}"
        )


def _run_text(run: RunRecord) -> str:
    when = run.started_at.replace("T", " ").replace("Z", " UTC")
    ending = "completed" if run.outcome == "completed" else "stopped before it finished"
    return f"{when}, {ending}"


def _print_chunk_counts(paths: ServicePaths) -> None:
    from qdrant_client.http.exceptions import ApiException

    try:
        client = open_reader(paths)
        try:
            names = sorted(collection.name for collection in client.get_collections().collections)
            counts = {name: client.count(name, exact=True).count for name in names}
        finally:
            client.close()
    except (ServiceNotRunningError, KeysMissingError) as exc:
        typer.echo(f"  chunks: can't count them. {exc}")
        return
    except ApiException as exc:
        typer.echo(f"  chunks: can't count them ({type(exc).__name__})")
        return
    if not counts:
        typer.echo("  chunks: none yet")
    for name, count in counts.items():
        typer.echo(f"  chunks: {count} in collection {name}")


@app.command()
def status() -> None:
    """Show whether the service is running. Exit code 0 when running, 3 when stopped."""
    paths = _service_paths()
    report = service_status(paths)
    if report.running is None:
        typer.echo("Qdrant service: stopped")
        if report.stale_record:
            typer.echo(
                "  A run record is left from a process that has ended. Start or stop clear it."
            )
        _print_index_summary(paths)
        typer.echo("Start it with: irisk-rag start")
        raise typer.Exit(code=3)

    record = report.running.record
    typer.echo(f"Qdrant service: {'running' if report.ready else 'running, not ready yet'}")
    typer.echo(f"  PID: {record.pid}")
    typer.echo(f"  address: {LOOPBACK}, REST port {record.rest_port}, gRPC port {record.grpc_port}")
    typer.echo(f"  version: {report.version or 'unknown'}")
    try:
        typer.echo(f"  memory: {_format_size(report.running.process.memory_info().rss)}")
    except psutil.Error:
        typer.echo("  memory: unknown")
    _print_index_summary(paths)
    if report.ready:
        _print_chunk_counts(paths)


@app.command()
def stop() -> None:
    """Stop the Qdrant service. The index is kept."""
    paths = _service_paths()
    running = find_running(paths)
    if running is not None:
        typer.echo(f"Asking Qdrant (PID {running.record.pid}) to shut down...")
    try:
        result = stop_service(paths)
    except ServiceError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None

    if result.cleared_stale:
        typer.echo(_STALE_RECORD_NOTE)
    if result.stopped is None:
        typer.echo("Qdrant isn't running. Nothing was stopped.")
        return
    typer.echo(f"Stopped. The index is kept in {paths.qdrant}")
    if not result.clean:
        reason = (
            "Windows can't ask it to shut down"
            if sys.platform == "win32"
            else f"it didn't shut down within {int(STOP_TIMEOUT_SECONDS)} seconds"
        )
        typer.echo(
            f"Qdrant was ended at once, because {reason}. "
            "It recovers from its write-ahead log at the next start."
        )


@app.command()
def serve(
    browser: bool = typer.Option(
        True, "--browser/--no-browser", help="Open the search page in the default browser."
    ),
) -> None:
    """Run the search page, the read-only API and MCP for agents on this computer, and sync the
    synced folders on a schedule. It starts Qdrant if it isn't running, and runs until Ctrl+C.
    Qdrant keeps running after it."""
    # Imported here, so other commands don't spend time loading the web framework.
    from irisk_context_rag import serve as serving
    from irisk_context_rag.web.app import STATIC_DIR, create_app, page_built

    _, config = _load_config_or_exit()
    paths = _service_paths()
    port = config.server.port
    if port_in_use(port):
        typer.echo(
            f"Port {port} on this computer is already in use, maybe by another irisk-rag serve. "
            "Stop it, or choose another port in the [server] section of config.toml. "
            "Nothing was started.",
            err=True,
        )
        raise typer.Exit(code=1)
    _start_qdrant(paths, config.service)
    try:
        check_ready(models_dir(), _model_set(config.embedding))
    except ModelsNotReadyError as exc:
        typer.echo(f"Warning: {exc}. Until then, search answers with an error.")
    schedule = _sync_schedule(config, paths)
    server = serving.api_server(create_app(config, paths), port)
    page = f"http://{LOOPBACK}:{port}/"
    typer.echo(
        f"The search page is at {page} and the API at {page}api/status, on this computer only. "
        "Press Ctrl+C to stop."
    )
    typer.echo(f"MCP for AI agents is at {page}mcp. docs/agent-usage.md has their config.")
    if not page_built():
        typer.echo(
            f"Warning: the search page's files are missing from {STATIC_DIR}, so only the API "
            "answers. Download the code again, or build them with: npm run build, in ui/"
        )
    elif browser:
        typer.echo("Opening the search page in your browser.")
        serving.open_when_listening(server, page)
    try:
        if schedule is not None:
            schedule.start()
        server.run()
    except KeyboardInterrupt:
        pass  # Ctrl+C is how serve ends.
    finally:
        if schedule is not None:
            schedule.stop()
    typer.echo(
        "Stopped the search page, the API and the scheduled sync. "
        "Qdrant keeps running until: irisk-rag stop"
    )


@app.command()
def mcp() -> None:
    """Run the read-only MCP server over stdio, for an AI agent's client, whose config entry runs
    this command. It reads the index and never starts Qdrant: serve or start does."""
    # Imported here, so other commands don't spend time loading the MCP SDK.
    from irisk_context_rag.mcp_server.server import run_stdio
    from irisk_context_rag.retrieval.access import ReadAccess

    _, config = _load_config_or_exit()  # Its errors go to stderr: stdout is the protocol's.
    if sys.stdin.isatty():
        typer.echo(
            "This is the MCP server for an AI agent, whose client starts it and talks to it "
            "through stdin and stdout. Press Ctrl+C to stop it.",
            err=True,
        )
    try:
        run_stdio(ReadAccess(config, _service_paths()))
    except KeyboardInterrupt:
        pass


def _sync_schedule(config: AppConfig, paths: ServicePaths) -> SyncSchedule | None:
    """The scheduled sync, or None when the config turns it off or has no synced folders."""
    from irisk_context_rag.serve import SYNC_LOG, SyncProcess, sync_command

    projects = sorted(name for name, project in config.projects.items() if project.synced_folders)
    if not config.sync.enabled:
        typer.echo("Scheduled sync: off, because the config's [sync] section says enabled = false.")
        return None
    if not projects:
        typer.echo("Scheduled sync: off, because no project in the config has synced_folders.")
        return None
    minutes = config.sync.interval_minutes
    log = paths.logs / SYNC_LOG
    process = SyncProcess(sync_command(), log)

    def report(run: ScheduledRun) -> None:
        when = run.started_at.astimezone().strftime("%H:%M")
        if run.error is not None:
            outcome = f"couldn't run ({run.error})"
        elif run.exit_code == 0:
            outcome = "done"
        else:
            outcome = f"needs attention, exit code {run.exit_code}"
        typer.echo(
            f"Scheduled sync from {when}: {outcome}, after {_duration(run.seconds)}. "
            f"Its output: {log}. The next one starts in {minutes} min."
        )

    typer.echo(
        f"Scheduled sync: now, then {minutes} min after each run ends, for project(s) "
        f"{', '.join(projects)}. Each run replaces its output in {log}"
    )
    return SyncSchedule(process.run, minutes * 60, report, process.stop)


_DOCUMENT_ID_PREFIX = re.compile(r"[0-9a-f-]{8,36}")


def _read_manifest_or_exit(paths: ServicePaths) -> Manifest | None:
    try:
        return open_manifest_read_only(paths.state)
    except ManifestError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None


def _note_unconfigured(config: AppConfig, project: str) -> None:
    if project not in config.projects:
        known = ", ".join(sorted(config.projects))
        typer.echo(
            f"Note: '{_printable(project)}' isn't in the config. Configured projects: {known}"
        )


@sources_app.command("list")
def sources_list(
    project: Annotated[
        str | None,
        typer.Option(
            "--project", help="Project ID. Without it, the config's default_project.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """List a project's indexed documents. Works with the service stopped."""
    _, config = _load_config_or_exit()
    project = _project_or_exit(config, project)
    paths = _service_paths()
    models = _model_set(config.embedding)
    collection = collection_name(models)
    _note_unconfigured(config, project)
    manifest = _read_manifest_or_exit(paths)
    records = []
    if manifest is not None:
        try:
            records = manifest.documents(collection, project)
        except ManifestError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from None
        finally:
            manifest.close()
    if not records:
        typer.echo(f"Nothing is indexed in project '{_printable(project)}' with {models.dense}.")
        return

    chunks = sum(record.chunk_count for record in records)
    typer.echo(
        f"Project '{project}': {len(records)} document(s), {chunks} chunk(s), "
        f"in collection {collection}"
    )
    for record in records:
        if record.complete:
            when = (record.indexed_at or "").replace("T", " ").replace("Z", " UTC")
            state = f"indexed {when}"
        else:
            state = "not finished: run the ingest again"
        typer.echo(f"\n  {record.document_id}  {record.chunk_count} chunk(s), {state}")
        typer.echo(f"    {_printable(record.source_key)}")
        if record.web_url:
            typer.echo(f"    in SharePoint: {_printable(record.web_url)}")
        if record.tags:
            typer.echo(f"    tags: {', '.join(record.tags)}")


@sources_app.command("remove")
def sources_remove(
    document_id: Annotated[
        str,
        typer.Argument(
            help="The ID that `sources list` shows. Its first 8 characters are enough when no "
            "other document's ID starts with them."
        ),
    ],
    project: Annotated[
        str | None,
        typer.Option(
            "--project", help="Project ID. Without it, the config's default_project.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Remove a document from the index, after asking you. The file itself isn't touched."""
    _, config = _load_config_or_exit()
    project = _project_or_exit(config, project)
    paths = _service_paths()
    wanted = document_id.strip().lower()
    if not _DOCUMENT_ID_PREFIX.fullmatch(wanted):
        typer.echo(
            f"That isn't a document ID. To see them: irisk-rag sources list --project {project}\n"
            "Nothing was removed.",
            err=True,
        )
        raise typer.Exit(code=1)
    _note_unconfigured(config, project)

    manifest = _read_manifest_or_exit(paths)
    matches = []
    if manifest is not None:
        try:
            matches = manifest.find(project, wanted)
        except ManifestError as exc:
            typer.echo(f"{exc}. Nothing was removed.", err=True)
            raise typer.Exit(code=1) from None
        finally:
            manifest.close()
    found = sorted({record.document_id for record in matches})
    if not found:
        typer.echo(
            f"No document in project '{project}' has an ID starting with {wanted}. "
            "Nothing was removed.",
            err=True,
        )
        raise typer.Exit(code=1)
    if len(found) > 1:
        typer.echo(f"More than one document's ID starts with {wanted}. Give more of it:", err=True)
        for candidate in found:
            typer.echo(f"  {candidate}", err=True)
        typer.echo("Nothing was removed.", err=True)
        raise typer.Exit(code=1)

    record = matches[0]
    client = _open_writer_or_exit(paths, "Nothing was removed.")
    try:
        typer.echo(f"This removes a document from the index of project '{project}':")
        typer.echo(f"  {_printable(record.source_key)}")
        typer.echo(f"  {record.chunk_count} chunk(s), document ID {record.document_id}")
        typer.echo("The file itself isn't touched, and ingesting it again would add it back.")
        if not typer.confirm("Remove it?", default=False):
            typer.echo("Nothing was removed.")
            raise typer.Exit(code=1)
        try:
            with IngestLock(paths.state):
                writable = open_manifest(paths.state)
                try:
                    collections = remove_document(
                        project, record.document_id, IndexWriter(client), writable
                    )
                finally:
                    writable.close()
        except LockBusyError as exc:
            typer.echo(f"{exc}. Nothing was removed.", err=True)
            raise typer.Exit(code=1) from None
        except (IndexWriteError, ManifestError) as exc:
            typer.echo(
                f"{exc}.\nThe removal didn't finish. Running the same command again finishes it.",
                err=True,
            )
            raise typer.Exit(code=1) from None
    finally:
        client.close()
    where = ", ".join(collections) if collections else "no collection"
    typer.echo(f"Removed. Its chunks are gone from {where}, and the manifest no longer lists it.")


@sources_app.command("prune")
def sources_prune(
    project: Annotated[
        str | None,
        typer.Option(
            "--project", help="Project ID. Without it, the config's default_project.",
            show_default=False,
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="List what would be removed, and remove nothing. Works with the service stopped.",
        ),
    ] = False,
) -> None:
    """Remove the documents synced from a folder that's no longer in the config, after asking you
    once. A sync leaves them, because it reads only the folders in the config. The files
    themselves aren't touched."""
    _, config = _load_config_or_exit()
    project = _project_or_exit(config, project)
    try:
        scope = config.scope_for(project)
    except ConfigError as exc:
        typer.echo(f"{exc}\nNothing was removed.", err=True)
        raise typer.Exit(code=1) from None
    paths = _service_paths()
    collection = collection_name(_model_set(config.embedding))
    # Like `sources remove`, a stopped service is reported before anything is listed or asked.
    client = None if dry_run else _open_writer_or_exit(paths, "Nothing was removed.")
    try:
        records = _documents_or_exit(paths, collection, project)
        found = unlisted_documents(scope, records)
        if not found:
            typer.echo(
                f"No document in project '{project}' comes from a synced folder that's no longer "
                "in the config. Nothing to remove."
            )
            return
        _print_unlisted(found, len(records) - len(found))
        if client is None:
            typer.echo(
                "Dry run: nothing was removed. To remove them, which asks you first:\n"
                f"  irisk-rag sources prune --project {project}"
            )
            return
        # D15: removal asks every time, with no option to skip. Here it asks once for the list.
        if not typer.confirm("Remove them from the index?", default=False):
            typer.echo("Nothing was removed.")
            raise typer.Exit(code=1)
        removed, chunks, left = _prune(
            client, paths, scope, collection, {record.document_id for record in found}
        )
    finally:
        if client is not None:
            client.close()
    typer.echo(
        f"Removed {removed} document(s) and their {chunks} chunk(s) from the index. "
        f"{left} document(s) stay in project '{project}'."
    )


def _documents_or_exit(paths: ServicePaths, collection: str, project: str) -> list[DocumentRecord]:
    manifest = _read_manifest_or_exit(paths)
    if manifest is None:
        return []
    try:
        return manifest.documents(collection, project)
    except ManifestError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    finally:
        manifest.close()


def _print_unlisted(found: list[DocumentRecord], staying: int) -> None:
    """List the documents `sources prune` would remove, under the folder each came from."""
    by_folder: dict[str, list[DocumentRecord]] = {}
    for record in found:
        by_folder.setdefault(former_folder(record), []).append(record)
    for folder, records in sorted(by_folder.items()):
        chunks = sum(record.chunk_count for record in records)
        typer.echo(
            f"\nFrom {_printable(folder)}, which is no longer in the config: "
            f"{len(records)} document(s), {chunks} chunk(s)"
        )
        for record in sorted(records, key=lambda record: record.display_path):
            typer.echo(f"  {_printable(record.display_path)}")
    chunks = sum(record.chunk_count for record in found)
    typer.echo(
        f"\nTo remove: {len(found)} document(s), {chunks} chunk(s), from {len(by_folder)} "
        f"folder(s). The project's {staying} other document(s) stay, and no file is touched."
    )


def _prune(
    client: "QdrantClient",
    paths: ServicePaths,
    scope: ProjectScope,
    collection: str,
    confirmed: set[str],
) -> tuple[int, int, int]:
    """Remove the confirmed documents that are still unlisted. Return how many documents and
    chunks were removed, and how many documents the project keeps."""
    project = scope.project_id
    report = _report_result(project)
    chunks: list[int] = []

    def counted(result: DocumentResult) -> None:
        chunks.append(result.chunks)
        report(result)

    try:
        with IngestLock(paths.state):
            manifest = open_manifest(paths.state)
            try:
                # Listed again under the lock, in case a sync changed the index since.
                current = unlisted_documents(scope, manifest.documents(collection, project))
                chosen = [record for record in current if record.document_id in confirmed]
                counts = run_prune(project, chosen, IndexWriter(client), manifest, counted)
                left = len(manifest.documents(collection, project))
            finally:
                manifest.close()
    except LockBusyError as exc:
        typer.echo(f"{exc}. Nothing was removed.", err=True)
        raise typer.Exit(code=1) from None
    except (IndexWriteError, ManifestError) as exc:
        typer.echo(
            f"{exc}.\nThe removal stopped part way. Running the same command again finishes it.",
            err=True,
        )
        raise typer.Exit(code=1) from None
    except KeyboardInterrupt:
        typer.echo("\nStopped. Running the same command again finishes the job.", err=True)
        raise typer.Exit(code=130) from None
    return counts.removed, sum(chunks), left


@config_app.command("validate")
def config_validate(
    file: Annotated[
        Path | None,
        typer.Option(
            "--file", help="Config file to check. Defaults to the one in the home folder."
        ),
    ] = None,
) -> None:
    """Check a config file. Read-only: changes nothing."""
    path, config = _load_config_or_exit(file)
    typer.echo(f"Config OK: {path}")
    typer.echo(f"Projects: {', '.join(sorted(config.projects))}")
    for warning in config_warnings(config):
        typer.echo(f"Warning: {warning}")
