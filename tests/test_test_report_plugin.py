import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest
from artifact_inputs import ArtifactConfig, ArtifactFile
from plugin_config import PlatformConfig, PluginConfig
from report_logging import trace_timings, traced
from test_report_plugin import (
    GenerationResult,
    ObjectStoreContext,
    XmlSourceLink,
    build_aggregate_xml_source_links,
    build_job_xml_source_links,
    main,
    retain_job_artifacts,
    run_report_generation,
    upload_extra_artifacts,
    upload_report_artifacts,
)
from xml_inputs import XmlUpload


@pytest.mark.parametrize(
    "xml,exit_status,mode,retain",
    [
        ('<testsuite><testcase name="ok" /></testsuite>', "0", "minimal", False),
        (
            '<testsuite><testcase name="bad"><failure /></testcase></testsuite>',
            "0",
            "minimal",
            True,
        ),
        ('<testsuite><testcase name="bad"><error /></testcase></testsuite>', "0", "minimal", True),
        ("<testsuite>", "0", "minimal", True),
        ("<testsuite />", "0", "minimal", True),
        ('<testsuite><testcase name="ok" /></testsuite>', "1", "minimal", True),
        ('<testsuite><testcase name="ok" /></testsuite>', None, "minimal", True),
        ('<testsuite><testcase name="ok" /></testsuite>', "0", "full", True),
    ],
)
def test_retain_job_artifacts(tmp_path, xml, exit_status, mode, retain):
    report = tmp_path / "report.xml"
    report.write_text(xml, encoding="utf-8")
    config = SimpleNamespace(passed_artifacts=mode)
    assert (
        retain_job_artifacts(config, None, [XmlUpload(report, report.name)], exit_status) is retain
    )


def noop_collect_full_scope_job_summaries(**kwargs):
    return {}


@pytest.fixture(autouse=True)
def stub_full_scope_job_summaries(monkeypatch):
    monkeypatch.setattr(
        "test_report_plugin.collect_full_scope_job_summaries",
        noop_collect_full_scope_job_summaries,
    )
    monkeypatch.setattr(
        "test_report_plugin.collect_full_scope_job_summaries_for_xml",
        noop_collect_full_scope_job_summaries,
    )
    from object_store import ObjectAuth, StoreConfig

    monkeypatch.setattr(
        "test_report_plugin.resolve_object_store_context",
        lambda: ObjectStoreContext(
            StoreConfig("s3", "s3://bucket/prefix"), ObjectAuth(), "bucket", "prefix"
        ),
    )


def test_run_report_generation(tmp_path):
    # Setup mock JUnit XML
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    xml_file = xml_dir / "test.xml"
    xml_file.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<testsuites>
  <testsuite name="suite1" tests="1" failures="0">
    <testcase name="test1" />
  </testsuite>
</testsuites>
""")

    output_dir = tmp_path / "output"

    config = PluginConfig(
        scope="job",
        title="Test Report",
        variant="linux",
        execution_name="Execution",
        project_id="project",
        git_ref="refs/heads/main",
        build_id="1",
        job_id="1",
        build_url="http://example.com/build/1",
        platforms=[PlatformConfig(name="linux", path=xml_dir)],
        only_failures=False,
        annotate=True,
        fail_on_test_failures=False,
    )

    xml_url = "https://reports.example.com/project/build-1/linux/test.xml"
    result = run_report_generation(
        config,
        output_dir,
        xml_source_links={
            xml_file.resolve(): XmlSourceLink("project/build-1/linux/test.xml", xml_url)
        },
    )

    assert result.html_path.exists()
    assert result.summary_path.exists()
    html = result.html_path.read_text(encoding="utf-8")
    assert "test1 - linux" in html
    assert xml_url in html
    assert not (output_dir / "generation.log").exists()
    assert not hasattr(result, "log_path")


@pytest.mark.parametrize("scope", ["job", "full"])
def test_job_xml_source_links_use_uploaded_keys_and_artifacts_domain(tmp_path, scope):
    from object_store import ObjectAuth, StoreConfig

    xml = tmp_path / "nested" / "results.xml"
    xml.parent.mkdir()
    xml.write_text("<testsuites />", encoding="utf-8")
    config = PluginConfig(
        scope=scope,
        title="Test Report",
        variant="linux",
        execution_name=None,
        project_id="project",
        git_ref="refs/heads/main",
        build_id="build-1",
        job_id="job-1",
        build_url=None,
        platforms=[],
        only_failures=False,
        annotate=False,
        fail_on_test_failures=False,
    )
    context = ObjectStoreContext(
        StoreConfig("s3", "s3://bucket/prefix", artifacts_domain="reports.example.com"),
        ObjectAuth(),
        "bucket",
        "prefix",
    )

    links = build_job_xml_source_links(
        config, [XmlUpload(local_path=xml, object_relative_path="nested/results.xml")], context
    )

    link = links[xml.resolve()]
    assert link.key == (
        "prefix/project/refs/heads/main/reports/builds/build-1/variants/linux/jobs/job-1/"
        "xml/junit.zip"
    )
    assert link.url == f"https://reports.example.com/{link.key}#zip-member=nested%2Fresults.xml"


def test_aggregate_xml_source_links_preserve_discovered_keys_and_no_domain(tmp_path):
    from object_store import ObjectAuth, StoreConfig
    from report_downloads import DownloadedJobXml, JobXmlObject

    first = tmp_path / "linux" / "job-1" / "results.xml"
    second = tmp_path / "linux" / "job-2" / "results.xml"
    for path in (first, second):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<testsuites />", encoding="utf-8")
    downloaded = [
        DownloadedJobXml(
            JobXmlObject("linux", "job-1", "original/one.xml", "results.xml", 1), first
        ),
        DownloadedJobXml(
            JobXmlObject("linux", "job-2", "original/two.xml", "results.xml", 1), second
        ),
    ]
    context = ObjectStoreContext(
        StoreConfig("s3", "s3://bucket/prefix"), ObjectAuth(), "bucket", "prefix"
    )

    links = build_aggregate_xml_source_links(downloaded, context)

    assert links[first.resolve()].key == "original/one.xml"
    assert links[second.resolve()].key == "original/two.xml"
    assert links[first.resolve()].url is None
    assert links[second.resolve()].url is None


@pytest.mark.parametrize("scope", ["job", "full"])
def test_upload_report_artifacts(monkeypatch, tmp_path, scope):
    # Setup paths
    html_path = tmp_path / "index.html"
    html_path.write_text("html")
    summary_path = tmp_path / "summary.json"
    summary_path.write_text("{}")
    xml_path = tmp_path / "test.xml"
    xml_path.write_text("xml")

    generation = GenerationResult(
        html_path=html_path,
        summary_path=summary_path,
    )

    other_xml = tmp_path / "other.xml"
    other_xml.write_text("other xml")
    xml_uploads = [
        XmlUpload(local_path=xml_path, object_relative_path="test.xml"),
        XmlUpload(local_path=other_xml, object_relative_path="nested/other.xml"),
    ]

    config = PluginConfig(
        scope=scope,
        title="Test Report",
        variant="linux",
        execution_name=None,
        project_id="project",
        git_ref="refs/heads/main",
        build_id="1",
        job_id="123",
        build_url=None,
        platforms=[],
        only_failures=False,
        annotate=True,
        fail_on_test_failures=False,
    )

    # Mocks
    mock_s3 = MagicMock()
    mock_ssm = MagicMock()
    monkeypatch.setattr("test_report_plugin.aws_clients", lambda: (mock_s3, mock_ssm))

    from object_store import ObjectAuth, StoreConfig

    monkeypatch.setattr(
        "test_report_plugin.load_store_config",
        lambda ssm: StoreConfig(
            backend="s3",
            destination="s3://my-bucket/prefix",
            artifacts_domain="reports.example.com",
        ),
    )
    monkeypatch.setattr(
        "test_report_plugin.resolve_object_auth", lambda *args, **kwargs: ObjectAuth()
    )

    uploaded = []
    archive_contents = {}

    def fake_upload_file(cfg, auth, bucket, key, local_path, **kwargs):
        uploaded.append((bucket, key, local_path, kwargs))
        if local_path.suffix == ".zip":
            with ZipFile(local_path) as archive:
                archive_contents.update({name: archive.read(name) for name in archive.namelist()})
        from object_store import PublishedObject

        return PublishedObject(
            bucket=bucket,
            key=key,
            url=f"https://{cfg.artifacts_domain}/{key}",
            size_bytes=100,
        )

    monkeypatch.setattr("test_report_plugin.upload_file", fake_upload_file)
    monkeypatch.setattr("object_store.upload_file", fake_upload_file)
    monkeypatch.setattr("object_store.create_s3_client", lambda cfg, auth: MagicMock())

    upload_report_artifacts(config, generation, xml_uploads, None)

    assert len(uploaded) == (4 if scope == "full" else 3)
    xml_upload = next(item for item in uploaded if item[1].endswith("/xml/junit.zip"))
    assert (
        xml_upload[1]
        == "prefix/project/refs/heads/main/reports/builds/1/variants/linux/jobs/123/xml/junit.zip"
    )
    assert xml_upload[3]["content_type"] == "application/zip"
    assert xml_upload[3]["content_disposition"] == "attachment"
    base = "prefix/project/refs/heads/main/reports/builds/1/"
    report_prefix = base + ("full" if scope == "full" else "variants/linux/jobs/123")
    assert uploaded[-1][1] == report_prefix + "/summary.json"
    assert sum(item[1].endswith("/index.html") for item in uploaded) == 1
    assert (
        next(item[1] for item in uploaded if item[1].endswith("/index.html"))
        == report_prefix + "/index.html"
    )
    if scope == "full":
        assert uploaded[-2][1] == base + "variants/linux/jobs/123/summary.json"
    assert archive_contents == {"test.xml": b"xml", "nested/other.xml": b"other xml"}

    error = RuntimeError("XML upload failed")

    def failed_batch(*args, **kwargs):
        raise error

    monkeypatch.setattr("test_report_plugin.upload_files", failed_batch)
    uploaded.clear()
    with pytest.raises(RuntimeError) as caught:
        upload_report_artifacts(config, generation, xml_uploads, None)
    assert caught.value is error
    assert uploaded == []  # A failed batch must not publish summary.json.


@pytest.mark.parametrize("scope", ["job", "full"])
def test_upload_extra_artifacts_returns_summary_metadata(monkeypatch, tmp_path, scope):
    log_file = tmp_path / "test-logs-1.tar.gz"
    log_file.write_text("logs", encoding="utf-8")
    artifact = ArtifactConfig(name="Test logs", input_path=Path("test-logs-*.tar.gz"))
    artifact_file = ArtifactFile(
        config=artifact,
        local_path=log_file,
        relative_path="test-logs-1.tar.gz",
    )
    config = PluginConfig(
        scope=scope,
        title="Test Report",
        variant="linux",
        execution_name=None,
        project_id="project",
        git_ref="refs/heads/main",
        build_id="1",
        job_id="123",
        build_url=None,
        platforms=[],
        only_failures=False,
        annotate=True,
        fail_on_test_failures=False,
    )

    from object_store import ObjectAuth, PublishedObject, StoreConfig

    store_cfg = StoreConfig(
        backend="s3",
        destination="s3://my-bucket/prefix",
        artifacts_domain="reports.example.com",
    )
    context = ObjectStoreContext(
        store_cfg=store_cfg,
        auth=ObjectAuth(),
        bucket="my-bucket",
        prefix="prefix",
    )
    uploaded = []
    archive_contents = {}

    def fake_upload_file(cfg, auth, bucket, key, local_path, **kwargs):
        uploaded.append((bucket, key, local_path, kwargs))
        with ZipFile(local_path) as archive:
            archive_contents.update({name: archive.read(name) for name in archive.namelist()})
        return PublishedObject(
            bucket=bucket,
            key=key,
            url=f"https://{cfg.artifacts_domain}/{key}",
            size_bytes=local_path.stat().st_size,
        )

    monkeypatch.setattr("test_report_plugin.upload_file", fake_upload_file)
    monkeypatch.setattr("object_store.upload_file", fake_upload_file)
    monkeypatch.setattr("object_store.create_s3_client", lambda cfg, auth: MagicMock())

    metadata = upload_extra_artifacts(config, [artifact_file], context)

    assert uploaded[0][1] == (
        "prefix/project/refs/heads/main/reports/builds/1/variants/linux/jobs/123/artifacts/logs.zip"
    )
    assert uploaded[0][3]["content_type"] == "application/zip"
    assert uploaded[0][3]["content_disposition"] == "attachment"
    assert archive_contents == {"test-logs/test-logs-1.tar.gz": b"logs"}
    logical_key = (
        "prefix/project/refs/heads/main/reports/builds/1/variants/linux/jobs/123/artifacts/logs.zip"
    )
    assert metadata == [
        {
            "name": "Test logs",
            "input_path": "test-logs-*.tar.gz",
            "files": [
                {
                    "relative_path": "test-logs-1.tar.gz",
                    "key": logical_key,
                    "archive_member": "test-logs/test-logs-1.tar.gz",
                    "url": f"https://reports.example.com/{logical_key}#zip-member=test-logs%2Ftest-logs-1.tar.gz",
                    "size_bytes": 4,
                }
            ],
            "warnings": [],
        }
    ]


@pytest.mark.parametrize("log_level", ["error", "info", "fatal"])
@pytest.mark.parametrize("upload_fails", [False, True])
@pytest.mark.parametrize("phase_delay", [0.0, 0.01, 0.2])
def test_main_job_logs_uploaded_html_url(
    monkeypatch, tmp_path, capsys, log_level, upload_fails, phase_delay
):
    import test_report_plugin

    trace_timings.update({"report_generation": 99.0, "stale.category": 99.0})
    clock = [0.0]
    monkeypatch.setattr("report_logging.time.perf_counter", lambda: clock[0])

    def delayed(fn):
        def wrapped(*args, **kwargs):
            clock[0] += phase_delay
            return fn(*args, **kwargs)

        return wrapped

    for name in (
        "resolve_object_store_context",
        "collect_job_xml_uploads",
        "collect_artifact_files",
        "build_report_location",
    ):
        monkeypatch.setattr(test_report_plugin, name, delayed(getattr(test_report_plugin, name)))

    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_LOG_LEVEL": log_level,
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": str(xml_dir),
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    @traced("report.generate", category="report_generation")
    def fake_run_report_generation(config, output_dir, **kwargs):
        clock[0] += 2.0
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","logical_tests":0,"targets":1,"status_counts":{}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    @traced("report.upload", category="uploads")
    def fake_upload_report_artifacts(config, generation, xml_uploads, store_context=None):
        from object_store import PublishedObject

        clock[0] += 3.0
        if upload_fails:
            raise OSError("upload failed")
        return {
            "html": PublishedObject(
                "bucket",
                "prefix/job/index.html",
                "https://reports.example.com/job/index.html",
                4,
            ),
            "summary": PublishedObject("bucket", "prefix/job/summary.json", None, 2),
        }

    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", fake_upload_report_artifacts)

    assert main() == (1 if upload_fails else 0)
    assert "stale.category" not in trace_timings
    assert trace_timings["report_generation"] == pytest.approx(2.0)
    assert trace_timings["uploads"] == pytest.approx(3.0)
    assert trace_timings["storage_setup"] == pytest.approx(phase_delay)
    assert trace_timings["input_collection"] == pytest.approx(2 * phase_delay)
    assert trace_timings["report_metadata"] == pytest.approx(phase_delay)
    stderr = capsys.readouterr().err
    if log_level == "info" and not upload_fails:
        assert "HTML report: https://reports.example.com/job/index.html" in stderr
    else:
        assert "HTML report:" not in stderr
    if log_level == "fatal":
        assert "Timing summary:" not in stderr
    else:
        assert stderr.count("Timing summary:") == 1
        if phase_delay == 0.2:
            assert stderr.splitlines()[-1] == (
                "Timing summary: total=5.8s storage_setup=0.2s input_collection=0.4s report_generation=2.0s "
                "report_metadata=0.2s uploads=3.0s"
            )
        else:
            assert stderr.splitlines()[-1] == (
                "Timing summary: total=5.0s report_generation=2.0s uploads=3.0s"
            )
    if log_level == "error":
        assert "trace start" not in stderr
        assert "trace end" not in stderr
    if upload_fails:
        assert "FATAL Test report plugin failed: upload failed" in stderr


@pytest.mark.parametrize("timings", [{}, {"unit": 65}])
def test_main_job_annotation_context(monkeypatch, tmp_path, timings):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": str(xml_dir),
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            json.dumps(
                {
                    "root_status": "SUCCESSFUL",
                    "logical_tests": 0,
                    "targets": 1,
                    "status_counts": {},
                    "report_durations_seconds": timings,
                }
            ),
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    def fake_upload_report_artifacts(config, generation, xml_uploads, store_context=None):
        from object_store import PublishedObject

        return {
            "html": PublishedObject(
                "bucket",
                "prefix/job/index.html",
                "https://reports.example.com/job/index.html",
                4,
            )
        }

    annotations = []
    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", fake_upload_report_artifacts)
    monkeypatch.setattr(
        "test_report_plugin.create_buildkite_annotation",
        lambda body, context, style, priority, scope: annotations.append(
            (body, context, style, priority, scope)
        ),
    )

    assert main() == 0
    assert annotations[0][1:] == ("test-report:linux:job-1", "warning", 10, "job")
    assert "Cumulative test time per report" not in annotations[0][0]
    assert len(annotations) == (2 if timings else 1)
    if timings:
        assert annotations[1][1:] == ("test-report:linux:job-1:report-timings", "info", 5, "job")
        assert "| unit | 01m 05s |" in annotations[1][0]
        assert "Open full report" in annotations[1][0]
    assert "Open full report" in annotations[0][0]


def test_main_job_warns_when_command_failed_after_all_tests_passed_without_report_url(
    monkeypatch, tmp_path
):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": str(xml_dir),
            "BUILDKITE_COMMAND_EXIT_STATUS": "1",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","logical_tests":2,"targets":1,'
            '"status_counts":{"SUCCESSFUL":2}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    from object_store import PublishedObject

    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr(
        "test_report_plugin.upload_report_artifacts",
        lambda config, generation, xml_uploads, store_context=None: {
            "html": PublishedObject("bucket", "prefix/job/index.html", None, 4)
        },
    )
    annotations = []
    monkeypatch.setattr(
        "test_report_plugin.create_buildkite_annotation",
        lambda body, context, style, priority, scope: annotations.append(
            (body, context, style, priority, scope)
        ),
    )

    assert main() == 0
    assert annotations[0][1:] == ("test-report:linux:job-1", "warning", 10, "job")
    assert (
        "Step command exited with status 1 although all reported tests passed." in annotations[0][0]
    )
    assert "Open full report" not in annotations[0][0]


def test_main_job_collects_xml_from_junit_input_path(monkeypatch, tmp_path):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": str(xml_dir),
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    collected = []

    def fake_collect_job_xml_uploads(junit_input_path, variant):
        collected.append((junit_input_path, variant))
        return [XmlUpload(local_path=xml_dir / "test.xml", object_relative_path="test.xml")]

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","status_counts":{}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    uploaded_xml = []
    monkeypatch.setattr("test_report_plugin.collect_job_xml_uploads", fake_collect_job_xml_uploads)
    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr(
        "test_report_plugin.upload_report_artifacts",
        lambda config, generation, xml_uploads, store_context=None: (
            uploaded_xml.extend(xml_uploads) or {}
        ),
    )

    assert main() == 0
    assert collected == [(xml_dir, "linux")]
    assert [xml.object_relative_path for xml in uploaded_xml] == ["test.xml"]


def test_main_job_uses_tempfile_staging_by_default(monkeypatch, tmp_path):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": str(xml_dir),
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    generated_dirs = []

    def fake_run_report_generation(config, output_dir, **kwargs):
        generated_dirs.append(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","status_counts":{}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    def fake_upload_report_artifacts(config, generation, xml_uploads, store_context=None):
        assert generation.html_path.exists()
        assert generation.summary_path.exists()
        return {}

    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", fake_upload_report_artifacts)

    assert main() == 0
    assert len(generated_dirs) == 1
    assert ".buildkite-test-report" not in generated_dirs[0].parts
    assert generated_dirs[0].name == "report"
    assert not generated_dirs[0].exists()
    assert not (tmp_path / ".buildkite-test-report").exists()


def test_main_job_defaults_to_fail_when_summary_has_failed_tests(monkeypatch, tmp_path, capsys):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": str(xml_dir),
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"FAILED","status_counts":{"FAILED":1}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)

    monkeypatch.setattr(
        "test_report_plugin.upload_report_artifacts",
        lambda config, generation, xml_uploads, store_context=None: {},
    )

    assert main() == 64
    assert "fail_on_test_failures=true" in capsys.readouterr().err


def test_main_job_fails_when_summary_has_errored_tests(monkeypatch, tmp_path):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": str(xml_dir),
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"ERRORED","status_counts":{"ERRORED":1}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr(
        "test_report_plugin.upload_report_artifacts",
        lambda config, generation, xml_uploads, store_context=None: {},
    )

    assert main() == 64


@pytest.mark.parametrize(
    ("uploads_html", "expect_report_link"),
    [(True, True), (False, False)],
    ids=["report-available", "report-missing"],
)
@pytest.mark.parametrize("fail_on_test_failures", [False, True])
def test_main_job_annotates_malformed_junit_xml_regardless_of_exit_policy(
    monkeypatch, tmp_path, uploads_html, expect_report_link, fail_on_test_failures
):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "broken.xml").write_text("<testsuite>", encoding="utf-8")
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": str(xml_dir),
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_FAIL_ON_TEST_FAILURES": str(
                fail_on_test_failures
            ),
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","logical_tests":0,"status_counts":{},'
            '"malformed_junit_xml":[{"file":"broken.xml","platform":"linux",'
            '"error":"no element found: line 1, column 11"}]}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    from object_store import PublishedObject

    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr(
        "test_report_plugin.upload_report_artifacts",
        lambda config, generation, xml_uploads, store_context=None: (
            {
                "html": PublishedObject(
                    "bucket",
                    "prefix/job/index.html",
                    "https://reports.example.com/job/index.html",
                    4,
                )
            }
            if uploads_html
            else {}
        ),
    )
    annotations = []
    monkeypatch.setattr(
        "test_report_plugin.create_buildkite_annotation",
        lambda body, context, style, priority, scope: annotations.append(
            (body, context, style, priority, scope)
        ),
    )

    assert main() == (64 if fail_on_test_failures else 0)
    assert annotations[0][1:] == ("test-report:linux:job-1", "error", 10, "job")
    assert "Malformed JUnit XML" in annotations[0][0]
    assert "broken.xml (linux): no element found: line 1, column 11" in annotations[0][0]
    assert ("Open full report" in annotations[0][0]) is expect_report_link
    assert ("https://reports.example.com/job/index.html" in annotations[0][0]) is expect_report_link


def test_main_full_defaults_to_ignore_failed_tests_for_exit_status(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Full Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    from object_store import ObjectAuth, StoreConfig

    monkeypatch.setattr(
        "test_report_plugin.resolve_object_store_context",
        lambda: __import__(
            "test_report_plugin", fromlist=["ObjectStoreContext"]
        ).ObjectStoreContext(
            StoreConfig("s3", "s3://bucket/prefix"), ObjectAuth(), "bucket", "prefix"
        ),
    )

    def fake_collect_full_scope_xml(**kwargs):
        staged = kwargs["output_dir"] / "linux" / "job-1" / "test.xml"
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text("<testsuites />", encoding="utf-8")
        return []

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"FAILED","status_counts":{"FAILED":1}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    monkeypatch.setattr("test_report_plugin.collect_full_scope_xml", fake_collect_full_scope_xml)
    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr(
        "test_report_plugin.upload_report_artifacts",
        lambda config, generation, xml_uploads, store_context=None: {},
    )

    assert main() == 0


@pytest.mark.parametrize("timings", [{}, {"unit": 65}])
def test_main_full_annotation_context(monkeypatch, tmp_path, capsys, timings):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Full Tests",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    from object_store import ObjectAuth, StoreConfig

    monkeypatch.setattr(
        "test_report_plugin.resolve_object_store_context",
        lambda: __import__(
            "test_report_plugin", fromlist=["ObjectStoreContext"]
        ).ObjectStoreContext(
            StoreConfig("s3", "s3://bucket/prefix", artifacts_domain="reports.example.com"),
            ObjectAuth(),
            "bucket",
            "prefix",
        ),
    )

    def fake_collect_full_scope_xml(**kwargs):
        from report_downloads import DownloadedJobXml, JobXmlObject

        staged = kwargs["output_dir"] / "linux" / "job-1" / "test.xml"
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text("<testsuites />", encoding="utf-8")
        return [
            DownloadedJobXml(
                object=JobXmlObject(
                    variant="linux",
                    job_id="job-1",
                    key="prefix/project/refs/heads/main/reports/builds/build-1/variants/linux/jobs/job-1/xml/test.xml",
                    relative_path="test.xml",
                    size_bytes=15,
                ),
                local_path=staged,
            )
        ]

    monkeypatch.setattr("test_report_plugin.collect_full_scope_xml", fake_collect_full_scope_xml)

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            json.dumps(
                {
                    "root_status": "SUCCESSFUL",
                    "logical_tests": 0,
                    "targets": 1,
                    "status_counts": {},
                    "report_durations_seconds": timings,
                }
            ),
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    def fake_upload_report_artifacts(config, generation, xml_uploads, store_context=None):
        from object_store import PublishedObject

        return {
            "html": PublishedObject(
                "bucket",
                "prefix/full/index.html",
                "https://reports.example.com/full/index.html",
                4,
            )
        }

    annotations = []
    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", fake_upload_report_artifacts)
    monkeypatch.setattr(
        "test_report_plugin.create_buildkite_annotation",
        lambda body, context, style, priority, scope: annotations.append(
            (body, context, style, priority, scope)
        ),
    )

    assert main() == 0
    assert annotations[0][1:] == ("test-report:full", "success", 10, "build")
    assert "Cumulative test time per report" not in annotations[0][0]
    assert len(annotations) == (2 if timings else 1)
    if timings:
        assert annotations[1][1:] == ("test-report:full:report-timings", "info", 5, "build")
        assert "| unit | 01m 05s |" in annotations[1][0]
        assert "Open full report" in annotations[1][0]
    stderr = capsys.readouterr().err
    assert stderr.count("Timing summary:") == 1
    assert stderr.splitlines()[-1].startswith("Timing summary: total=")


def test_main_full_zero_xml_creates_error_annotation(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Full Tests",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    from object_store import ObjectAuth, StoreConfig

    monkeypatch.setattr(
        "test_report_plugin.resolve_object_store_context",
        lambda: __import__(
            "test_report_plugin", fromlist=["ObjectStoreContext"]
        ).ObjectStoreContext(
            StoreConfig("s3", "s3://bucket/prefix", artifacts_domain="reports.example.com"),
            ObjectAuth(),
            "bucket",
            "prefix",
        ),
    )

    def fake_collect_full_scope_xml(**kwargs):
        staged = kwargs["output_dir"] / "linux" / "job-1" / "test.xml"
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text("<testsuites />", encoding="utf-8")
        return []

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","logical_tests":1,"targets":2,"status_counts":{"SUCCESSFUL":1}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    def fake_upload_report_artifacts(config, generation, xml_uploads, store_context=None):
        from object_store import PublishedObject

        return {
            "html": PublishedObject(
                "bucket",
                "prefix/full/index.html",
                "https://reports.example.com/full/index.html",
                4,
            )
        }

    annotations = []
    monkeypatch.setattr("test_report_plugin.collect_full_scope_xml", fake_collect_full_scope_xml)
    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", fake_upload_report_artifacts)
    monkeypatch.setattr(
        "test_report_plugin.create_buildkite_annotation",
        lambda body, context, style, priority, scope: annotations.append(
            (body, context, style, priority, scope)
        ),
    )

    assert main() == 0
    assert annotations[0][1:] == ("test-report:full", "error", 10, "build")
    assert "No JUnit XML was found" in annotations[0][0]
    stderr = capsys.readouterr().err
    assert "No JUnit XML was found" in stderr
    assert stderr.count("Timing summary:") == 1
    assert "report_generation=" not in stderr.splitlines()[-1]
    assert "uploads=" not in stderr.splitlines()[-1]


def test_main_full_variant_annotation_context(monkeypatch, tmp_path):
    xml_dir = tmp_path / "xml"
    xml_dir.mkdir()
    (xml_dir / "test.xml").write_text("<testsuites />", encoding="utf-8")

    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Full Tests",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    from object_store import ObjectAuth, StoreConfig

    monkeypatch.setattr(
        "test_report_plugin.resolve_object_store_context",
        lambda: __import__(
            "test_report_plugin", fromlist=["ObjectStoreContext"]
        ).ObjectStoreContext(
            StoreConfig("s3", "s3://bucket/prefix", artifacts_domain="reports.example.com"),
            ObjectAuth(),
            "bucket",
            "prefix",
        ),
    )

    def fake_collect_full_scope_xml(**kwargs):
        from report_downloads import DownloadedJobXml, JobXmlObject

        staged = kwargs["output_dir"] / "linux" / "job-1" / "test.xml"
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text("<testsuites />", encoding="utf-8")
        return [
            DownloadedJobXml(
                object=JobXmlObject(
                    variant="linux",
                    job_id="job-1",
                    key="prefix/project/refs/heads/main/reports/builds/build-1/variants/linux/jobs/job-1/xml/test.xml",
                    relative_path="test.xml",
                    size_bytes=15,
                ),
                local_path=staged,
            )
        ]

    monkeypatch.setattr("test_report_plugin.collect_full_scope_xml", fake_collect_full_scope_xml)

    def fake_run_report_generation(config, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","logical_tests":0,"targets":1,"status_counts":{}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    def fake_upload_report_artifacts(config, generation, xml_uploads, store_context=None):
        from object_store import PublishedObject

        return {
            "html": PublishedObject(
                "bucket",
                "prefix/full/index.html",
                "https://reports.example.com/full/index.html",
                4,
            )
        }

    annotations = []
    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", fake_upload_report_artifacts)
    monkeypatch.setattr(
        "test_report_plugin.create_buildkite_annotation",
        lambda body, context, style, priority, scope: annotations.append(
            (body, context, style, priority, scope)
        ),
    )

    assert main() == 0
    assert annotations == [(annotations[0][0], "test-report:full", "success", 10, "build")]


def test_main_full_scope_downloads_xml_from_object_store(monkeypatch, tmp_path):
    generated = tmp_path / "generated"
    source_path = tmp_path / "local-fallback"
    source_path.mkdir()
    (source_path / "fallback.xml").write_text("<testsuites />", encoding="utf-8")

    env = {
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Full Tests",
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
        "BUILDKITE_PIPELINE_SLUG": "project",
        "BUILDKITE_BUILD_ID": "build-1",
        "BUILDKITE_BRANCH": "main",
    }
    monkeypatch.setattr("os.environ", env)

    mock_s3 = MagicMock()
    mock_ssm = MagicMock()
    monkeypatch.setattr("test_report_plugin.aws_clients", lambda: (mock_s3, mock_ssm))

    from object_store import ObjectAuth, StoreConfig
    from report_downloads import DownloadedJobXml, JobXmlObject

    store_cfg = StoreConfig(
        backend="s3",
        destination="s3://bucket/prefix",
        artifacts_domain="reports.example.com",
    )
    auth = ObjectAuth()
    monkeypatch.setattr("test_report_plugin.load_store_config", lambda ssm: store_cfg)
    monkeypatch.setattr("test_report_plugin.resolve_object_auth", lambda *args, **kwargs: auth)

    staged_xml_paths = []

    def fake_collect_full_scope_xml(**kwargs):
        assert kwargs["bucket"] == "bucket"
        assert kwargs["destination_prefix"] == "prefix"
        assert kwargs["project_id"] == "project"
        assert kwargs["git_ref"] == "refs/heads/main"
        assert kwargs["build_id"] == "build-1"
        stage_root = kwargs["output_dir"]
        local_path = stage_root / "linux" / "job-1" / "results.xml"
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_text("<testsuites />", encoding="utf-8")
        staged_xml_paths.append(local_path)
        return [
            DownloadedJobXml(
                object=JobXmlObject(
                    variant="linux",
                    job_id="job-1",
                    key="prefix/project/refs/heads/main/reports/variants/linux/builds/build-1/jobs/job-1/xml/results.xml",
                    relative_path="results.xml",
                    size_bytes=15,
                ),
                local_path=local_path,
            )
        ]

    monkeypatch.setattr("test_report_plugin.collect_full_scope_xml", fake_collect_full_scope_xml)

    captured = {}

    def fake_run_report_generation(config, output_dir, **kwargs):
        captured["platforms"] = [(p.name, p.path) for p in config.platforms]
        output_dir = generated
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","status_counts":{"SUCCESSFUL":1}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    uploaded_xml = []

    def fake_upload_report_artifacts(config, generation, xml_uploads, store_context=None):
        uploaded_xml.extend(xml_uploads)
        from object_store import PublishedObject

        return {
            "html": PublishedObject(
                "bucket",
                "prefix/full/index.html",
                "https://reports.example.com/full/index.html",
                4,
            )
        }

    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", fake_upload_report_artifacts)

    exit_code = main()

    assert exit_code == 0
    assert captured["platforms"] == [("linux", staged_xml_paths[0].parent.parent)]
    assert [xml.object_relative_path for xml in uploaded_xml] == ["linux/job-1/results.xml"]


def test_main_aggregate_attaches_job_artifacts_to_source_not_root(monkeypatch):
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Full Tests",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_BRANCH": "main",
        },
    )

    from object_store import ObjectAuth, StoreConfig
    from report_downloads import DownloadedJobXml, JobXmlObject

    store_cfg = StoreConfig(
        backend="s3",
        destination="s3://bucket/prefix",
        artifacts_domain="reports.example.com",
    )
    monkeypatch.setattr(
        "test_report_plugin.resolve_object_store_context",
        lambda: __import__(
            "test_report_plugin", fromlist=["ObjectStoreContext"]
        ).ObjectStoreContext(store_cfg, ObjectAuth(), "bucket", "prefix"),
    )

    def fake_collect_full_scope_xml(**kwargs):
        local_path = kwargs["output_dir"] / "linux" / "job-1" / "results.xml"
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_text("<testsuites />", encoding="utf-8")
        return [
            DownloadedJobXml(
                object=JobXmlObject(
                    variant="linux",
                    job_id="job-1",
                    key="prefix/project/refs/heads/main/reports/builds/build-1/variants/linux/jobs/job-1/xml/results.xml",
                    relative_path="results.xml",
                    size_bytes=15,
                ),
                local_path=local_path,
            )
        ]

    monkeypatch.setattr("test_report_plugin.collect_full_scope_xml", fake_collect_full_scope_xml)
    monkeypatch.setattr(
        "test_report_plugin.collect_full_scope_job_summaries",
        lambda **kwargs: {
            "job-1": {
                "variant": "linux",
                "job_id": "job-1",
                "artifacts": [
                    {
                        "name": "Test logs",
                        "input_path": "test-logs-*.tar.gz",
                        "files": [
                            {
                                "relative_path": "test-logs-1.tar.gz",
                                "key": "prefix/project/refs/heads/main/reports/builds/build-1/variants/linux/jobs/job-1/artifacts/test-logs/test-logs-1.tar.gz",
                                "url": "https://reports.example.com/prefix/project/refs/heads/main/reports/builds/build-1/variants/linux/jobs/job-1/artifacts/test-logs/test-logs-1.tar.gz",
                                "size_bytes": 4,
                            }
                        ],
                        "warnings": [],
                    }
                ],
            }
        },
    )

    captured = {}

    def fake_run_report_generation(config, output_dir, **kwargs):
        captured.update(kwargs)
        output_dir.mkdir(parents=True, exist_ok=True)
        html_path = output_dir / "index.html"
        summary_path = output_dir / "summary.json"
        html_path.write_text("html", encoding="utf-8")
        summary_path.write_text(
            '{"root_status":"SUCCESSFUL","status_counts":{"SUCCESSFUL":1}}',
            encoding="utf-8",
        )
        return GenerationResult(html_path=html_path, summary_path=summary_path)

    monkeypatch.setattr("test_report_plugin.run_report_generation", fake_run_report_generation)
    uploaded_summary = {}

    def capture_aggregate_summary(config, generation, xml_uploads, store_context=None):
        uploaded_summary.update(json.loads(generation.summary_path.read_text(encoding="utf-8")))
        return {}

    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", capture_aggregate_summary)

    assert main() == 0
    assert captured["artifacts"] == []
    links_by_job = captured["source_artifacts_by_job_id"]
    assert list(links_by_job) == ["job-1"]
    assert links_by_job["job-1"][0].name == "Test logs"
    assert links_by_job["job-1"][0].relative_path == "test-logs-1.tar.gz"
    assert uploaded_summary["discovered_xml"] == {"variants": 1, "jobs": 1, "files": 1}
    assert "job_artifacts" not in uploaded_summary


def test_main_aggregate_renders_job_manifest_artifacts_in_html(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Full test report",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "quasardb-build",
            "BUILDKITE_BUILD_ID": "019edee4-9015-4e35-8327-3c6db7823db",
            "BUILDKITE_BRANCH": "sc-19176/buildkite-capture-logs-of-test-runner-in-test-report",
            "BUILDKITE_BUILD_URL": "https://buildkite.com/quasar-1/quasardb-build/builds/691",
        },
    )

    from object_store import ObjectAuth, PublishedObject, StoreConfig
    from report_downloads import collect_full_scope_job_summaries

    build_id = "019edee4-9015-4e35-8327-3c6db7823db"
    job_id = "019edee4-29d1-47ea-b9c8-c2f04c145ad8"
    variant = "windows-haswell-release"
    base_prefix = (
        "quasardb-build/refs/heads/sc-19176/"
        "buildkite-capture-logs-of-test-runner-in-test-report/"
        f"reports/builds/{build_id}/variants"
    )
    xml_key = (
        f"{base_prefix}/{variant}/jobs/{job_id}/xml/"
        "build/Release/test-reports/qdb_aggregation_test.xml"
    )
    summary_key = f"{base_prefix}/{variant}/jobs/{job_id}/summary.json"
    artifact_url = (
        f"https://cid-artifacts.quasar.ai/{base_prefix}/{variant}/jobs/{job_id}/"
        "artifacts/test-logs/test-logs-1781858440.tar.gz"
    )
    summary = {
        "artifacts": [
            {
                "name": "Test logs",
                "input_path": "test-logs-*.tar.gz",
                "files": [
                    {
                        "relative_path": "test-logs-1781858440.tar.gz",
                        "key": (
                            f"{base_prefix}/{variant}/jobs/{job_id}/"
                            "artifacts/test-logs/test-logs-1781858440.tar.gz"
                        ),
                        "url": artifact_url,
                        "size_bytes": 123,
                    }
                ],
                "warnings": [],
            }
        ]
    }
    xml = (
        '<testsuites><testsuite name="qdb_unit_tests">'
        '<testcase classname="aggregation.correlation" '
        'name="double_identical_high_covariance" time="0"/>'
        "</testsuite></testsuites>"
    )

    class FakeObject:
        def __init__(self, key, size_bytes):
            self.key = key
            self.size_bytes = size_bytes

    def fake_list_objects(cfg, auth, bucket, prefix):
        assert prefix == base_prefix
        return [
            FakeObject(xml_key, len(xml)),
            FakeObject(summary_key, len(json.dumps(summary))),
        ]

    def fake_download_file(cfg, auth, bucket, key, local_path, **kwargs):
        local_path.parent.mkdir(parents=True, exist_ok=True)
        if key == xml_key:
            local_path.write_text(xml, encoding="utf-8")
        elif key == summary_key:
            local_path.write_text(json.dumps(summary), encoding="utf-8")
        else:  # pragma: no cover - guard for unexpected object-store access
            raise AssertionError(key)

    monkeypatch.setattr("report_downloads.list_objects", fake_list_objects)
    monkeypatch.setattr("report_downloads.download_file", fake_download_file)
    monkeypatch.setattr("report_downloads.create_s3_client", lambda cfg, auth: MagicMock())
    monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_AGGREGATE_DOWNLOAD_PARALLEL", "2")

    def collect_summaries(**kwargs):
        assert kwargs["download_parallel"] == 2
        return collect_full_scope_job_summaries(**kwargs)

    monkeypatch.setattr(
        "test_report_plugin.collect_full_scope_job_summaries",
        collect_summaries,
    )
    monkeypatch.setattr(
        "test_report_plugin.resolve_object_store_context",
        lambda: ObjectStoreContext(
            StoreConfig(
                backend="s3",
                destination="s3://bucket",
                artifacts_domain="cid-artifacts.quasar.ai",
            ),
            ObjectAuth(),
            "bucket",
            "",
        ),
    )

    uploaded_html = tmp_path / "aggregate-index.html"

    def fake_upload_file(cfg, auth, bucket, key, local_path, **kwargs):
        if key.endswith("/full/index.html"):
            uploaded_html.write_text(local_path.read_text(encoding="utf-8"), encoding="utf-8")
        return PublishedObject(
            bucket=bucket,
            key=key,
            url=f"https://cid-artifacts.quasar.ai/{key}",
            size_bytes=local_path.stat().st_size,
        )

    monkeypatch.setattr("test_report_plugin.upload_file", fake_upload_file)
    monkeypatch.setattr("object_store.upload_file", fake_upload_file)
    monkeypatch.setattr("object_store.create_s3_client", lambda cfg, auth: MagicMock())

    assert main() == 0
    html = uploaded_html.read_text(encoding="utf-8")
    assert "sourceArtifacts" in html
    assert "Test logs" in html
    assert artifact_url in html
    match = re.search(
        r'<script id="report-data" type="application/json">(.*?)</script>', html, re.DOTALL
    )
    assert match is not None
    data = json.loads(match.group(1))
    node_names = [node["name"] for node in data[0]["testNodes"]]
    assert "qdb_aggregation_test" in node_names
    assert "aggregation.correlation" in node_names
    assert "double_identical_high_covariance" in node_names


def test_create_zip_preserves_group_paths_and_stores_compressed_logs(tmp_path):
    from test_report_plugin import create_zip

    log = tmp_path / "log.json"
    log.write_text("repeated log line" * 1000)
    compressed = tmp_path / "server.tar.gz"
    compressed.write_bytes(b"already compressed")
    output = tmp_path / "logs.zip"
    create_zip(
        [(log, "api/log.json"), (log, "other/log.json"), (compressed, "server/server.tar.gz")],
        output,
    )
    with ZipFile(output) as archive:
        assert archive.namelist() == ["api/log.json", "other/log.json", "server/server.tar.gz"]
        assert archive.read("api/log.json") == log.read_bytes()
        assert archive.read("other/log.json") == log.read_bytes()
        assert archive.read("server/server.tar.gz") == compressed.read_bytes()
        assert archive.getinfo("api/log.json").compress_type == ZIP_DEFLATED
        assert archive.getinfo("server/server.tar.gz").compress_type == ZIP_STORED


@pytest.mark.parametrize(
    "report_xml,exit_status,mode,expected_uploads",
    [
        ('<testsuite><testcase name="ok" /></testsuite>', "0", "minimal", 0),
        ('<testsuite><testcase name="ok" /></testsuite>', "0", "full", 1),
        ('<testsuite><testcase name="ok" /></testsuite>', "1", "minimal", 1),
        ('<testsuite><testcase name="bad"><failure /></testcase></testsuite>', "0", "minimal", 1),
    ],
)
def test_main_job_uploads_additional_artifacts_by_policy(
    monkeypatch, tmp_path, report_xml, exit_status, mode, expected_uploads
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Job report",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_JUNIT_INPUT_PATH": "report.xml",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_PASSED_ARTIFACTS": mode,
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_FAIL_ON_TEST_FAILURES": "false",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_ARTIFACTS_0_NAME": "Logs",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_ARTIFACTS_0_INPUT_PATH": "runner.log",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_COMMAND_EXIT_STATUS": exit_status,
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build",
            "BUILDKITE_JOB_ID": "job",
            "BUILDKITE_BRANCH": "main",
        },
    )
    (tmp_path / "report.xml").write_text(report_xml, encoding="utf-8")
    (tmp_path / "runner.log").write_text("output", encoding="utf-8")
    upload_artifacts = MagicMock(return_value=[])
    monkeypatch.setattr("test_report_plugin.upload_extra_artifacts", upload_artifacts)
    captured = {}

    def capture_report(config, generation, xml_uploads, store_context=None):
        captured.update(json.loads(generation.summary_path.read_text(encoding="utf-8")))
        assert len(xml_uploads) == 1
        return {}

    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", capture_report)
    assert main() == 0
    assert upload_artifacts.call_count == expected_uploads
    if expected_uploads == 0:
        assert captured["artifacts"] == []


@pytest.mark.parametrize(
    "artifact_name,expected_status",
    [
        (None, 0),
        ("Runner logs", 0),
        ("Test execution artifacts", 1),
        ("test-execution-artifacts", 1),
        ("TEST EXECUTION ARTIFACTS", 1),
        ("Test_execution_artifacts", 1),
    ],
)
def test_main_manifest_only_job_without_declared_reports(
    monkeypatch, tmp_path, artifact_name, expected_status, capsys
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Manifest report",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_MANIFEST_INPUT_PATH": "manifest.json",
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build",
            "BUILDKITE_JOB_ID": "job",
            "BUILDKITE_BRANCH": "main",
        },
    )
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "execution_id": "execution",
                "name": "launcher-only",
                "status": "completed",
                "exit_code": 0,
                "reports": [],
                "artifacts": [],
            }
        ),
        encoding="utf-8",
    )
    if artifact_name:
        monkeypatch.setenv("BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_ARTIFACTS_0_NAME", artifact_name)
        monkeypatch.setenv(
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_ARTIFACTS_0_INPUT_PATH", "runner.log"
        )
        (tmp_path / "runner.log").write_text("log content", encoding="utf-8")
    upload_artifacts = MagicMock(return_value=[])
    monkeypatch.setattr("test_report_plugin.upload_extra_artifacts", upload_artifacts)
    captured = {}

    def capture_report(config, generation, xml_uploads, store_context=None):
        captured.update(json.loads(generation.summary_path.read_text(encoding="utf-8")))
        assert len(xml_uploads) == 1
        assert xml_uploads[0].local_path.name == "launcher.xml"
        return {}

    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", capture_report)

    assert main() == expected_status
    if expected_status:
        upload_artifacts.assert_not_called()
        assert captured == {}
        assert (
            "Test execution artifacts is reserved for launcher manifests" in capsys.readouterr().err
        )
    else:
        upload_artifacts.assert_called_once()
        assert captured["root_status"] == "SUCCESSFUL"
        assert captured["status_counts"]["SUCCESSFUL"] == 1


@pytest.mark.parametrize(
    "mode", ["legacy-job", "manifest-job", "legacy-full", "manifest-full", "legacy-aggregate"]
)
@pytest.mark.parametrize("fail_on_test_failures", [False, True])
def test_malformed_junit_exit_policy_with_real_report_generation(
    monkeypatch, tmp_path, mode, fail_on_test_failures
):
    from report_downloads import DownloadedJobXml, JobXmlObject

    monkeypatch.chdir(tmp_path)
    environment = {
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Malformed report",
        "BUILDKITE_PLUGIN_QDB_TEST_REPORT_ANNOTATE": "false",
        "BUILDKITE_PIPELINE_SLUG": "project",
        "BUILDKITE_BUILD_ID": "build",
        "BUILDKITE_JOB_ID": "job",
        "BUILDKITE_BRANCH": "main",
    }
    if not mode.endswith("aggregate"):
        environment.update(
            {
                "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_VARIANT": "linux",
                "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_FAIL_ON_TEST_FAILURES": str(
                    fail_on_test_failures
                ),
            }
        )
        key = "MANIFEST_INPUT_PATH" if mode.startswith("manifest-") else "JUNIT_INPUT_PATH"
        environment["BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_" + key] = (
            "manifest.json" if mode.startswith("manifest-") else "broken.xml"
        )
    if mode.endswith("full"):
        environment = {
            key.replace(
                "BUILDKITE_PLUGIN_QDB_TEST_REPORT_JOB_", "BUILDKITE_PLUGIN_QDB_TEST_REPORT_FULL_"
            ): value
            for key, value in environment.items()
        }
    monkeypatch.setattr("os.environ", environment)
    (tmp_path / "broken.xml").write_text("<testsuite>", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "execution_id": "execution",
                "name": "launch",
                "status": "completed",
                "exit_code": 0,
                "reports": [{"path": "broken.xml", "role": "junit", "required": True}],
            }
        ),
        encoding="utf-8",
    )

    def download_reports(**kwargs):
        staged = kwargs["output_dir"] / "linux" / "job" / "broken.xml"
        staged.parent.mkdir(parents=True)
        staged.write_text("<testsuite>", encoding="utf-8")
        return [
            DownloadedJobXml(
                JobXmlObject("linux", "job", "xml/broken.xml", "broken.xml", 11), staged
            )
        ]

    monkeypatch.setattr("test_report_plugin.collect_full_scope_xml", download_reports)
    monkeypatch.setattr("test_report_plugin.upload_extra_artifacts", lambda *args: [])
    captured = {}

    def capture_report(config, generation, xml_uploads, store_context=None):
        captured.update(json.loads(generation.summary_path.read_text(encoding="utf-8")))
        assert generation.html_path.is_file()
        return {}

    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", capture_report)

    assert main() == (64 if not mode.endswith("aggregate") and fail_on_test_failures else 0)
    if mode.startswith("manifest-"):
        assert captured["status_counts"]["ERRORED"] == 1
        assert "Invalid JUnit report" in captured["failed_test_cases"][0]["reason"]
    else:
        assert len(captured["malformed_junit_xml"]) == 1
        assert "no element found" in captured["malformed_junit_xml"][0]["error"]


@pytest.mark.parametrize(("scope", "workers"), [("job", 1), ("aggregate", 8)])
def test_run_report_generation_selects_scope_parse_workers(tmp_path, monkeypatch, scope, workers):
    captured = {}
    monkeypatch.setattr(
        "test_report_plugin.junit_html_report.generate_html_report",
        lambda **kwargs: captured.update(kwargs),
    )
    config = PluginConfig(
        scope=scope,
        title="Report",
        variant=None,
        execution_name=None,
        project_id="project",
        git_ref="refs/heads/main",
        build_id="1",
        job_id=None,
        build_url=None,
        platforms=[],
        only_failures=False,
        annotate=False,
        fail_on_test_failures=False,
        aggregate_parse_workers=8,
    )
    run_report_generation(config, tmp_path / "output")
    assert captured["parse_workers"] == workers


@pytest.mark.parametrize("mode", ["job", "full"])
@pytest.mark.parametrize("status", ["passed", "failed", "skipped"])
@pytest.mark.parametrize("timings", [False, True])
def test_local_report_generates_once_with_correct_annotation_scope(
    monkeypatch, tmp_path, mode, status, timings
):
    from object_store import PublishedObject

    failed = status == "failed"

    xml = tmp_path / "results.xml"
    xml.write_text(
        '<testsuite name="suite"><testcase name="case" time="'
        + ("2" if timings else "0")
        + '">'
        + (
            '<failure message="broken" />'
            if failed
            else "<skipped />"
            if status == "skipped"
            else ""
        )
        + "</testcase></testsuite>",
        encoding="utf-8",
    )
    prefix = "BUILDKITE_PLUGIN_QDB_TEST_REPORT_" + mode.upper()
    monkeypatch.setattr(
        "os.environ",
        {
            "BUILDKITE_PLUGIN_QDB_TEST_REPORT_TITLE": "Tests",
            prefix + "_VARIANT": "linux",
            prefix + "_JUNIT_INPUT_PATH": str(xml),
            "BUILDKITE_PIPELINE_SLUG": "project",
            "BUILDKITE_BUILD_ID": "build-1",
            "BUILDKITE_JOB_ID": "job-1",
            "BUILDKITE_BRANCH": "main",
            "BUILDKITE_COMMAND_EXIT_STATUS": "1" if failed else "0",
        },
    )
    generate = MagicMock(wraps=run_report_generation)
    monkeypatch.setattr("test_report_plugin.run_report_generation", generate)
    downloads = MagicMock(side_effect=AssertionError("local mode must not download XML"))
    monkeypatch.setattr("test_report_plugin.collect_full_scope_xml", downloads)
    uploads = []

    def capture_upload(config, generation, xml_uploads, store_context=None):
        uploads.append(
            (config.scope, json.loads(generation.summary_path.read_text()), len(xml_uploads))
        )
        return {
            "html": PublishedObject(
                "bucket",
                config.scope + "/index.html",
                "https://reports.example.com/" + config.scope,
                1,
            )
        }

    monkeypatch.setattr("test_report_plugin.upload_report_artifacts", capture_upload)
    annotate = MagicMock()
    monkeypatch.setattr("test_report_plugin.create_buildkite_annotation", annotate)
    assert main() == (64 if failed else 0)
    assert generate.call_count == 1
    downloads.assert_not_called()
    assert len(uploads) == 1
    assert uploads[0][0] == mode
    assert uploads[0][2] == 1
    assert annotate.call_count == (2 if timings else 1)
    context = "test-report:full" if mode == "full" else "test-report:linux:job-1"
    scope = "build" if mode == "full" else "job"
    call = annotate.call_args_list[0]
    expected_style = (
        "error" if failed else "warning" if mode == "job" and status == "skipped" else "success"
    )
    assert call[0][1:3] == (context, expected_style)
    assert ("This job report has 0 passing tests." in call[0][0]) == (
        mode == "job" and status in ("failed", "skipped")
    )
    assert call[1]["scope"] == scope
    if timings:
        call = annotate.call_args_list[1]
        assert call[0][1:3] == (context + ":report-timings", "info")
        assert call[1]["scope"] == scope
    if mode == "full":
        assert uploads[0][1]["discovered_xml"] == {"variants": 1, "jobs": 1, "files": 1}
        assert uploads[0][1]["job_artifacts"] == [
            {"variant": "linux", "job_id": "job-1", "artifacts": []}
        ]
