from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from report_logging import validate_log_level


@dataclass(frozen=True)
class PlatformConfig:
    name: str
    path: Path


@dataclass(frozen=True)
class ArtifactConfig:
    name: str
    input_path: Path


def _get_default_parse_workers() -> int:
    cores = os.cpu_count() or 1
    # ProcessPoolExecutor supports at most 61 workers on Windows.
    return min(cores, 61) if os.name == "nt" else cores


@dataclass(frozen=True)
class PluginConfig:
    scope: str
    title: str
    variant: str | None
    execution_name: str | None
    project_id: str
    git_ref: str
    build_id: str
    job_id: str | None
    build_url: str | None
    platforms: list[PlatformConfig]
    only_failures: bool
    annotate: bool
    fail_on_test_failures: bool
    junit_input_path: Path | None = None
    manifest_input_path: Path | None = None
    commit: str | None = None
    repo: str | None = None
    artifacts: list[ArtifactConfig] = field(default_factory=list)
    aggregate_parse_workers: int = field(default_factory=_get_default_parse_workers)
    aggregate_download_parallel: int = 32
    aggregate_download_concurrency: int = 4
    log_level: str = "error"
    upload_parallel: int = field(default_factory=lambda: os.cpu_count() or 1)
    annotation_report_limit: int = 20
    passed_artifacts: str = "minimal"
    full: bool = False


def _get_env(key: str, default: str | None = None) -> str | None:
    return os.environ.get(key, default)


def _has_env_with_prefix(prefix: str) -> bool:
    env_prefix = f"{prefix}_"
    return any(key.startswith(env_prefix) for key in os.environ)


def _get_bool_env(key: str, default: bool) -> bool:
    val = os.environ.get(key)
    if val is None:
        return default
    return val.lower() in ("true", "on", "1")


def _get_int_env(key: str, default: int) -> int:
    val = os.environ.get(key)
    if val is None or val == "":
        return default
    try:
        parsed = int(val)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer") from exc
    if parsed < 1:
        raise ValueError(f"{key} must be greater than 0")
    return parsed


def _get_list_env(prefix: str) -> list[str]:
    values: list[str] = []
    idx = 0
    while True:
        value = _get_env(f"{prefix}_{idx}")
        if value is None:
            break
        if value:
            values.append(value)
        idx += 1
    return values


def _get_artifact_configs(prefix: str) -> list[ArtifactConfig]:
    values: list[ArtifactConfig] = []
    idx = 0
    while True:
        item_prefix = f"{prefix}_{idx}"
        name = _get_env(f"{item_prefix}_NAME")
        input_path = _get_env(f"{item_prefix}_INPUT_PATH")
        if name is None and input_path is None:
            break
        if not name:
            raise ValueError(f"artifact {idx} requires name")
        if not input_path:
            raise ValueError(f"artifact {idx} requires input_path")
        values.append(ArtifactConfig(name=name, input_path=Path(input_path)))
        idx += 1
    return values


def resolve_buildkite_git_ref() -> str:
    tag = _get_env("BUILDKITE_TAG")
    if tag:
        return f"refs/tags/{tag}"
    branch = _get_env("BUILDKITE_BRANCH")
    if branch:
        return f"refs/heads/{branch}"
    raise ValueError("missing Buildkite git ref: expected BUILDKITE_TAG or BUILDKITE_BRANCH")


def load_plugin_config() -> PluginConfig:
    title = _get_env("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE")
    if not title:
        raise ValueError("missing required config: title")

    modes = [
        mode
        for mode in ("job", "full", "aggregate")
        if _has_env_with_prefix("BUILDKITE_PLUGIN_QDB_TEST_REPORT_" + mode.upper())
    ]
    if len(modes) > 1:
        raise ValueError("configure exactly one of job, full, or aggregate")
    if _get_env("BUILDKITE_PLUGIN_QDB_TEST_REPORT_FULL") is not None:
        raise ValueError("full must be an object with local report options")
    scope = modes[0] if modes else "aggregate"
    input_prefix = "BUILDKITE_PLUGIN_QDB_TEST_REPORT_" + scope.upper()

    execution_name = _get_env("BUILDKITE_PLUGIN_QDB_TEST_REPORT_EXECUTION_NAME")

    project_id = _get_env("BUILDKITE_PLUGIN_QDB_TEST_REPORT_PROJECT_ID") or _get_env(
        "BUILDKITE_PIPELINE_SLUG"
    )
    if not project_id:
        raise ValueError("missing required config: project_id (BUILDKITE_PIPELINE_SLUG not set)")

    build_id = _get_env("BUILDKITE_BUILD_ID")
    if not build_id:
        raise ValueError("missing required config: build_id (BUILDKITE_BUILD_ID not set)")

    job_id = _get_env("BUILDKITE_JOB_ID")
    build_url = _get_env("BUILDKITE_BUILD_URL")
    commit = _get_env("BUILDKITE_COMMIT")
    repo = _get_env("BUILDKITE_REPO")

    git_ref = resolve_buildkite_git_ref()

    only_failures = _get_bool_env("BUILDKITE_PLUGIN_QDB_TEST_REPORT_ONLY_FAILURES", False)
    annotate = _get_bool_env("BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE", True)
    annotation_report_limit = _get_int_env(
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATION_REPORT_LIMIT", 20
    )
    log_level = validate_log_level(_get_env("BUILDKITE_PLUGIN_QDB_TEST_REPORT_LOG_LEVEL", "error"))
    aggregate_parse_workers = _get_int_env(
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_PARSE_WORKERS", _get_default_parse_workers()
    )
    if os.name == "nt":
        aggregate_parse_workers = min(aggregate_parse_workers, 61)
    aggregate_download_parallel = _get_int_env(
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_DOWNLOAD_PARALLEL", 32
    )
    aggregate_download_concurrency = _get_int_env(
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_DOWNLOAD_CONCURRENCY", 4
    )
    upload_parallel = _get_int_env(
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_UPLOAD_PARALLEL", os.cpu_count() or 1
    )

    manifest_input = _get_env(input_prefix + "_MANIFEST_INPUT_PATH")

    variant: str | None
    junit_input_path: Path | None
    fail_on_test_failures: bool
    artifacts: list[ArtifactConfig]

    if scope != "aggregate":
        variant = _get_env(input_prefix + "_VARIANT")
        junit_input_path_raw = _get_env(input_prefix + "_JUNIT_INPUT_PATH")
        junit_input_path = Path(junit_input_path_raw) if junit_input_path_raw else None
        if not variant:
            raise ValueError(scope + " requires variant")
        if junit_input_path is None and not manifest_input:
            raise ValueError(scope + " requires junit_input_path or manifest_input_path")
        if not job_id:
            raise ValueError(scope + " requires BUILDKITE_JOB_ID")

        fail_on_test_failures = _get_bool_env(input_prefix + "_FAIL_ON_TEST_FAILURES", True)
        passed_artifacts = _get_env(input_prefix + "_PASSED_ARTIFACTS", "minimal")
        if passed_artifacts not in ("minimal", "full"):
            raise ValueError(f"{scope}.passed_artifacts must be minimal or full")
        artifacts = _get_artifact_configs(input_prefix + "_ARTIFACTS")
        platforms = (
            [PlatformConfig(name=variant, path=junit_input_path)] if junit_input_path else []
        )
    else:
        variant = None
        junit_input_path = None
        fail_on_test_failures = False
        passed_artifacts = "minimal"
        artifacts = []
        platforms = []

    return PluginConfig(
        scope=scope,
        title=title,
        variant=variant,
        execution_name=execution_name,
        project_id=project_id,
        git_ref=git_ref,
        build_id=build_id,
        job_id=job_id,
        build_url=build_url,
        platforms=platforms,
        only_failures=only_failures,
        annotate=annotate,
        annotation_report_limit=annotation_report_limit,
        fail_on_test_failures=fail_on_test_failures,
        junit_input_path=junit_input_path,
        manifest_input_path=Path(manifest_input) if manifest_input else None,
        commit=commit,
        repo=repo,
        artifacts=artifacts,
        aggregate_parse_workers=aggregate_parse_workers,
        aggregate_download_parallel=aggregate_download_parallel,
        aggregate_download_concurrency=aggregate_download_concurrency,
        log_level=log_level,
        upload_parallel=upload_parallel,
        passed_artifacts=passed_artifacts,
    )
