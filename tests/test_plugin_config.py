import os
from pathlib import Path

import pytest
from plugin_config import ArtifactConfig, PlatformConfig, load_plugin_config


@pytest.fixture(autouse=True)
def bk_env(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PIPELINE_SLUG", "my-pipeline")
    monkeypatch.setenv("BUILDKITE_BUILD_ID", "build-123")
    monkeypatch.setenv("BUILDKITE_BRANCH", "main")


def test_load_plugin_config_job_block_minimal(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "My Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT", "linux-x64")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", "reports/junit")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job-id-456")
    monkeypatch.setenv("BUILDKITE_BUILD_URL", "https://buildkite.com/build-123")
    monkeypatch.setenv("BUILDKITE_COMMIT", "0123456789abcdef0123456789abcdef01234567")
    monkeypatch.setenv("BUILDKITE_REPO", "https://github.com/acme/project.git")

    cfg = load_plugin_config()

    assert cfg.scope == "job"
    assert cfg.title == "My Report"
    assert cfg.variant == "linux-x64"
    assert cfg.junit_input_path == Path("reports/junit")
    assert cfg.platforms == [PlatformConfig(name="linux-x64", path=Path("reports/junit"))]
    assert cfg.project_id == "my-pipeline"
    assert cfg.git_ref == "refs/heads/main"
    assert cfg.build_id == "build-123"
    assert cfg.job_id == "job-id-456"
    assert cfg.build_url == "https://buildkite.com/build-123"
    assert cfg.commit == "0123456789abcdef0123456789abcdef01234567"
    assert cfg.repo == "https://github.com/acme/project.git"
    assert cfg.annotate is True
    assert cfg.annotation_report_limit == 20
    assert cfg.fail_on_test_failures is True
    assert cfg.passed_artifacts == "minimal"
    assert cfg.artifacts == []
    assert cfg.log_level == "error"
    assert cfg.upload_parallel == (os.cpu_count() or 1)


@pytest.mark.parametrize(("cores", "expected"), [(12, 12), (None, 1)])
def test_upload_parallel_defaults_to_agent_cores(monkeypatch, cores, expected):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setattr("plugin_config.os.cpu_count", lambda: cores)
    assert load_plugin_config().upload_parallel == expected


@pytest.mark.parametrize("value", ["0", "-1", "invalid"])
def test_upload_parallel_rejects_invalid_values(monkeypatch, value):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_UPLOAD_PARALLEL", value)
    with pytest.raises(ValueError, match="UPLOAD_PARALLEL"):
        load_plugin_config()


@pytest.mark.parametrize("value", ["0", "-1", "invalid", "1.5"])
def test_annotation_report_limit_rejects_invalid_values(monkeypatch, value):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATION_REPORT_LIMIT", value)
    with pytest.raises(ValueError, match="ANNOTATION_REPORT_LIMIT"):
        load_plugin_config()


def test_annotation_report_limit_can_be_configured(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATION_REPORT_LIMIT", "7")
    assert load_plugin_config().annotation_report_limit == 7


def test_upload_parallel_can_be_configured(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_UPLOAD_PARALLEL", "128")
    assert load_plugin_config().upload_parallel == 128


def test_passed_artifacts_can_be_full(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT", "linux")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", "junit")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job-1")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_PASSED_ARTIFACTS", "full")
    assert load_plugin_config().passed_artifacts == "full"


def test_passed_artifacts_rejects_invalid_value(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT", "linux")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", "junit")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job-1")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_PASSED_ARTIFACTS", "unknown")
    with pytest.raises(ValueError, match="job.passed_artifacts"):
        load_plugin_config()


@pytest.mark.parametrize("level", ["debug", "info", "warning", "error", "fatal", "INFO"])
def test_load_plugin_config_log_level(monkeypatch, level):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "My Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_LOG_LEVEL", level)
    assert load_plugin_config().log_level == level.lower()


def test_load_plugin_config_rejects_invalid_log_level(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "My Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_LOG_LEVEL", "verbose")
    with pytest.raises(ValueError, match="log_level must be one of"):
        load_plugin_config()


def test_load_plugin_config_job_artifacts(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "My Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT", "linux-x64")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", "reports/junit")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_ARTIFACTS_0_NAME", "Test logs")
    monkeypatch.setenv(
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_ARTIFACTS_0_INPUT_PATH", "test-logs-*.tar.gz"
    )
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_ARTIFACTS_1_NAME", "Server logs")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_ARTIFACTS_1_INPUT_PATH", "logs")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job-id-456")

    cfg = load_plugin_config()

    assert cfg.artifacts == [
        ArtifactConfig(name="Test logs", input_path=Path("test-logs-*.tar.gz")),
        ArtifactConfig(name="Server logs", input_path=Path("logs")),
    ]


def test_load_plugin_config_defaults_to_aggregate_when_no_job_block(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Full Report")

    cfg = load_plugin_config()

    assert cfg.scope == "aggregate"
    assert cfg.fail_on_test_failures is False
    assert cfg.variant is None
    assert cfg.junit_input_path is None
    assert cfg.platforms == []
    assert cfg.commit is None
    assert cfg.repo is None
    assert cfg.aggregate_download_parallel == 32
    assert cfg.aggregate_download_concurrency == 4


def test_load_plugin_config_aggregate_download_options(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Full Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_DOWNLOAD_PARALLEL", "16")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_DOWNLOAD_CONCURRENCY", "2")

    cfg = load_plugin_config()

    assert cfg.scope == "aggregate"
    assert cfg.aggregate_download_parallel == 16
    assert cfg.aggregate_download_concurrency == 2


def test_load_plugin_config_job_can_disable_fail_on_test_failures(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Job Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT", "linux")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", "r1")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job-1")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_FAIL_ON_TEST_FAILURES", "false")

    cfg = load_plugin_config()

    assert cfg.fail_on_test_failures is False


def test_load_plugin_config_common_options_are_top_level(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "T")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_EXECUTION_NAME", "Execution")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_PROJECT_ID", "project-x")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_ONLY_FAILURES", "true")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE", "false")

    cfg = load_plugin_config()

    assert cfg.execution_name == "Execution"
    assert cfg.project_id == "project-x"
    assert cfg.only_failures is True
    assert cfg.annotate is False


def test_load_plugin_config_git_ref_tag(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "T")
    monkeypatch.setenv("BUILDKITE_TAG", "v1.2.3")
    monkeypatch.setenv("BUILDKITE_BRANCH", "main")

    cfg = load_plugin_config()
    assert cfg.git_ref == "refs/tags/v1.2.3"


def test_load_plugin_config_git_ref_missing(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "T")
    monkeypatch.delenv("BUILDKITE_TAG", raising=False)
    monkeypatch.delenv("BUILDKITE_BRANCH", raising=False)

    with pytest.raises(ValueError, match="missing Buildkite git ref"):
        load_plugin_config()


def test_load_plugin_config_missing_title(monkeypatch):
    with pytest.raises(ValueError, match="missing required config: title"):
        load_plugin_config()


def test_load_plugin_config_job_missing_variant(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "T")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", "p")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job-1")

    with pytest.raises(ValueError, match="job requires variant"):
        load_plugin_config()


def test_load_plugin_config_job_missing_junit_input_path(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "T")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT", "v")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job-1")

    with pytest.raises(ValueError, match="job requires junit_input_path"):
        load_plugin_config()


def test_load_plugin_config_job_missing_job_id(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "T")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT", "v")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", "p")
    monkeypatch.delenv("BUILDKITE_JOB_ID", raising=False)

    with pytest.raises(ValueError, match="job requires BUILDKITE_JOB_ID"):
        load_plugin_config()


@pytest.mark.parametrize("junit_path", [None, "reports/junit"])
def test_load_plugin_config_accepts_manifest_input(monkeypatch, junit_path):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT", "linux")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_MANIFEST_INPUT_PATH", "metadata")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job")
    monkeypatch.delenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", raising=False)
    if junit_path:
        monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH", junit_path)

    config = load_plugin_config()

    assert config.manifest_input_path == Path("metadata")
    assert config.junit_input_path == (Path(junit_path) if junit_path else None)
    assert config.platforms == ([PlatformConfig("linux", Path(junit_path))] if junit_path else [])


@pytest.mark.parametrize(("cores", "expected"), [(12, 12), (None, 1)])
def test_aggregate_parse_workers_default_to_agent_cores(monkeypatch, cores, expected):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setattr("plugin_config.os.cpu_count", lambda: cores)
    assert load_plugin_config().aggregate_parse_workers == expected


def test_aggregate_parse_workers_respect_windows_process_limit(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setattr(
        "plugin_config.os", SimpleNamespace(cpu_count=lambda: 128, name="nt", environ=os.environ)
    )
    assert load_plugin_config().aggregate_parse_workers == 61


def test_aggregate_parse_workers_override(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_PARSE_WORKERS", "8")
    assert load_plugin_config().aggregate_parse_workers == 8


@pytest.mark.parametrize("value", ["0", "-1", "invalid"])
def test_aggregate_parse_workers_reject_invalid_values(monkeypatch, value):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_PARSE_WORKERS", value)
    with pytest.raises(ValueError, match="AGGREGATE_PARSE_WORKERS must be"):
        load_plugin_config()


@pytest.mark.parametrize(
    ("platform", "requested", "expected"), [("nt", 128, 61), ("nt", 8, 8), ("posix", 128, 128)]
)
def test_explicit_parse_workers_respect_platform_limit(monkeypatch, platform, requested, expected):
    from types import SimpleNamespace

    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_PARSE_WORKERS", str(requested))
    monkeypatch.setattr(
        "plugin_config.os", SimpleNamespace(name=platform, cpu_count=lambda: 8, environ=os.environ)
    )
    assert load_plugin_config().aggregate_parse_workers == expected


@pytest.mark.parametrize("mode", ["job", "full"])
def test_local_report_mode_options(monkeypatch, mode):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    prefix = "BUILDKITE_PLUGIN_QDB_TEST_REPORT_" + mode.upper()
    monkeypatch.setenv(prefix + "_VARIANT", "linux")
    monkeypatch.setenv(prefix + "_MANIFEST_INPUT_PATH", "metadata/*.json")
    monkeypatch.setenv(prefix + "_FAIL_ON_TEST_FAILURES", "false")
    monkeypatch.setenv(prefix + "_ARTIFACTS_0_NAME", "Logs")
    monkeypatch.setenv(prefix + "_ARTIFACTS_0_INPUT_PATH", "logs/*")
    monkeypatch.setenv("BUILDKITE_JOB_ID", "job-1")
    config = load_plugin_config()
    assert config.scope == mode
    assert config.variant == "linux"
    assert config.manifest_input_path == Path("metadata/*.json")
    assert config.fail_on_test_failures is False
    assert config.artifacts == [ArtifactConfig("Logs", Path("logs/*"))]


@pytest.mark.parametrize("other", ["JOB_VARIANT", "AGGREGATE_PARSE_WORKERS"])
def test_full_mode_rejects_other_modes(monkeypatch, other):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_FULL_VARIANT", "linux")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_" + other, "1")
    with pytest.raises(ValueError, match="exactly one"):
        load_plugin_config()


def test_full_rejects_boolean_option(monkeypatch):
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE", "Report")
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_FULL", "true")
    with pytest.raises(ValueError, match="full must be an object"):
        load_plugin_config()
