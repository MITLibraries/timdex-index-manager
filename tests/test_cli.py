import json
import re
from unittest.mock import patch

import pytest
from click.exceptions import BadParameter, UsageError
from freezegun import freeze_time

from tim.cli import main, validate_bulk_cli_options
from tim.errors import BulkActionError

from .conftest import EXIT_CODES, my_vcr


def escape_ansi(line):
    """Escape ANSI color codes that are added to CLI output by rich-click."""
    ansi_escape = re.compile(r"(?:\x1B[@-_]|[\x80-\x9F])[0-?]*[ -/]*[@-~]")
    return ansi_escape.sub("", line)


@my_vcr.use_cassette("ping_localhost.yaml")
def test_main_group_no_options_configures_correctly_and_invokes_result_callback(
    caplog, monkeypatch, runner
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    result = runner.invoke(main, ["ping"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Logger 'root' configured with level=INFO" in caplog.text
    assert "OpenSearch client configured for endpoint 'localhost'" in caplog.text
    assert "Total time to complete process" in caplog.text


@my_vcr.use_cassette("ping_localhost.yaml")
def test_main_group_all_options_configures_correctly_and_invokes_result_callback(
    caplog, monkeypatch, runner
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    result = runner.invoke(main, ["--verbose", "--url", "localhost", "ping"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Logger 'root' configured with level=DEBUG" in caplog.text
    assert "OpenSearch client configured for endpoint 'localhost'" in caplog.text
    assert "Total time to complete process" in caplog.text


@my_vcr.use_cassette("ping_localhost.yaml")
def test_main_group_options_from_env_configures_correctly_and_invokes_result_callback(
    caplog, runner
):
    result = runner.invoke(main, ["ping"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Logger 'root' configured with level=INFO" in caplog.text
    assert "OpenSearch client configured for endpoint 'localhost'" in caplog.text
    assert "Total time to complete process" in caplog.text


@my_vcr.use_cassette("get_aliases.yaml")
def test_aliases(runner):
    result = runner.invoke(main, ["aliases"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Alias: alias-with-multiple-indexes" in result.stdout


@my_vcr.use_cassette("get_indexes.yaml")
def test_indexes(runner):
    result = runner.invoke(main, ["indexes"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Name: index-with-multiple-aliases" in result.stdout


@my_vcr.use_cassette("ping_localhost.yaml")
def test_ping(runner):
    result = runner.invoke(main, ["ping"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Name: docker-cluster" in result.stdout


def test_create_index_neither_name_nor_source_passed(runner):
    result = runner.invoke(main, ["create"])
    assert result.exit_code == EXIT_CODES["invalid_command"]
    assert "Must provide either a name or source for the new index." in result.stderr


def test_create_index_name_and_source_passed(runner):
    result = runner.invoke(
        main,
        ["create", "--index", "aspace-2022-09-01t12-34-56", "--source", "aspace"],
    )
    assert result.exit_code == EXIT_CODES["invalid_command"]
    assert (
        "Only one of --index and --source options is allowed, not both."
        in escape_ansi(result.stderr)
    )


def test_create_index_invalid_name_passed(runner):
    result = runner.invoke(main, ["create", "--index", "wrong"])
    assert result.exit_code == EXIT_CODES["invalid_command"]


def test_create_index_invalid_source_passed(runner):
    result = runner.invoke(main, ["create", "--source", "wrong"])
    assert result.exit_code == EXIT_CODES["invalid_command"]


@my_vcr.use_cassette("cli/create_index_exists.yaml")
def test_create_index_exists(caplog, runner):
    result = runner.invoke(main, ["create", "--index", "aspace-2022-09-20t15-59-38"])
    assert result.exit_code == EXIT_CODES["error"]
    assert (
        "tim.cli",
        40,
        (
            "Index 'aspace-2022-09-20t15-59-38' already exists in the cluster, cannot "
            "create."
        ),
    ) in caplog.record_tuples


@freeze_time("2022-09-01")
@my_vcr.use_cassette("cli/create_index_success.yaml")
def test_create_index_success(caplog, runner):
    result = runner.invoke(main, ["create", "--source", "aspace"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Index 'aspace-2022-09-01t00-00-00' created." in caplog.text


@my_vcr.use_cassette("delete_success.yaml")
def test_delete_index_with_force(runner):
    result = runner.invoke(main, ["delete", "-i", "test-index", "-f"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Index 'test-index' deleted." in result.stdout


@my_vcr.use_cassette("delete_success.yaml")
def test_delete_index_with_confirmation(monkeypatch, runner):
    monkeypatch.setattr("builtins.input", lambda _: "y")
    result = runner.invoke(main, ["delete", "-i", "test-index"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Index 'test-index' deleted." in result.stdout


@my_vcr.use_cassette("delete_without_confirmation.yaml")
def test_delete_index_without_confirmation(monkeypatch, runner):
    monkeypatch.setattr("builtins.input", lambda _: "n")
    result = runner.invoke(main, ["delete", "-i", "test-index"])
    assert result.exit_code == EXIT_CODES["error"]
    assert "Ok, index will not be deleted." in result.stdout


@my_vcr.use_cassette("demote_no_aliases_for_index.yaml")
def test_demote_index_no_aliases_for_index(runner):
    result = runner.invoke(main, ["demote", "-i", "test-index"])
    assert result.exit_code == EXIT_CODES["error"]
    assert (
        "Index 'test-index' has no aliases, please check aliases and try again."
        in result.stdout
    )


@my_vcr.use_cassette("demote_from_primary_alias_with_confirmation.yaml")
def test_demote_index_from_primary_alias_with_confirmation(monkeypatch, runner):
    monkeypatch.setattr("builtins.input", lambda _: "y")
    result = runner.invoke(main, ["demote", "-i", "test-index"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Index 'test-index' demoted from aliases: ['all-current']" in result.stdout


@my_vcr.use_cassette("demote_from_primary_alias_without_confirmation.yaml")
def test_demote_index_from_primary_alias_without_confirmation(monkeypatch, runner):
    monkeypatch.setattr("builtins.input", lambda _: "n")
    result = runner.invoke(main, ["demote", "-i", "test-index"])
    assert result.exit_code == EXIT_CODES["error"]
    assert "Ok, index will not be demoted." in result.stdout


@my_vcr.use_cassette("demote_no_primary_alias.yaml")
def test_demote_index_no_primary_alias(runner):
    result = runner.invoke(main, ["demote", "-i", "test-index"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Index 'test-index' demoted from aliases: ['not-primary']" in result.stdout


@my_vcr.use_cassette("promote_index.yaml")
def test_promote_index(caplog, runner):
    result = runner.invoke(main, ["promote", "-i", "testsource-index"])
    assert result.exit_code == EXIT_CODES["success"]
    assert "Index promoted" in caplog.text


# Test bulk record processing commands


@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_delete")
@patch("tim.opensearch.bulk_index")
def test_bulk_update_with_source_success(
    mock_bulk_index,
    mock_bulk_delete,
    mock_validate_bulk_cli_options,
    caplog,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_bulk_index.return_value = {
        "created": 1000,
        "updated": 0,
        "errors": 0,
        "total": 1000,
    }
    mock_bulk_delete.return_value = {"deleted": 0, "errors": 0, "total": 0}
    mock_validate_bulk_cli_options.return_value = "alma"

    with patch("tim.cli._publish_index_doc_count_metric"), patch("tim.cli.helpers.retry"):
        result = runner.invoke(
            main,
            [
                "bulk-update",
                "--source",
                "alma",
                "--run-date",
                "2024-12-01",
                "--run-id",
                "abc123",
                "tests/fixtures/dataset",
            ],
        )
    assert result.exit_code == EXIT_CODES["success"]
    assert (
        "Bulk update complete: "
        f'{{"index": {json.dumps(mock_bulk_index())}, '
        f'"delete": {json.dumps(mock_bulk_delete())}}}' in caplog.text
    )


@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_delete")
@patch("tim.opensearch.bulk_index")
def test_bulk_update_with_source_raise_bulk_indexing_error(
    mock_bulk_index,
    mock_bulk_delete,
    mock_validate_bulk_cli_options,
    caplog,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_bulk_index.side_effect = BulkActionError(
        action="index", record="alma:0", index="index", status=400, error="exception"
    )
    mock_bulk_delete.return_value = {"deleted": 0, "errors": 0, "total": 0}
    mock_validate_bulk_cli_options.return_value = "alma"

    with patch("tim.cli._publish_index_doc_count_metric"), patch("tim.cli.helpers.retry"):
        result = runner.invoke(
            main,
            [
                "bulk-update",
                "--source",
                "alma",
                "--run-date",
                "2024-12-01",
                "--run-id",
                "abc123",
                "tests/fixtures/dataset",
            ],
        )
    assert result.exit_code == EXIT_CODES["error"]


@pytest.mark.parametrize(
    ("initial_count", "created", "deleted", "expected_count"),
    [
        (100, 0, 0, 100),
        (100, 5, 0, 105),
        (100, 0, 3, 97),
        (100, 5, 3, 102),
        (0, 5, 0, 5),
    ],
)
@patch("tim.opensearch.get_index_doc_count")
@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_delete")
@patch("tim.opensearch.bulk_index")
def test_bulk_update_expected_doc_count_includes_created_records(
    mock_bulk_index,
    mock_bulk_delete,
    mock_validate_bulk_cli_options,
    mock_get_index_doc_count,
    initial_count,
    created,
    deleted,
    expected_count,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_get_index_doc_count.__name__ = "get_index_doc_count"
    mock_get_index_doc_count.return_value = initial_count
    mock_bulk_index.return_value = {
        "created": created,
        "updated": 0,
        "errors": 0,
        "total": created,
    }
    mock_bulk_delete.return_value = {"deleted": deleted, "errors": 0, "total": deleted}
    mock_validate_bulk_cli_options.return_value = "alma"

    with patch("tim.cli._publish_index_doc_count_metric") as mock_publish_metric:
        result = runner.invoke(
            main,
            [
                "bulk-update",
                "--source",
                "alma",
                "--run-date",
                "2024-12-01",
                "--run-id",
                "abc123",
                "tests/fixtures/dataset",
            ],
        )
    assert result.exit_code == EXIT_CODES["success"]
    mock_publish_metric.assert_called_once_with(
        mock_publish_metric.call_args.args[0], "alma", expected_count=expected_count
    )


@patch("tim.helpers.time.sleep")
@patch("tim.cli.CloudWatchMetricsClient")
@patch("tim.opensearch.get_index_doc_count")
@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_delete")
@patch("tim.opensearch.bulk_index")
def test_bulk_update_publishes_doc_count_after_new_records_are_visible(
    mock_bulk_index,
    mock_bulk_delete,
    mock_validate_bulk_cli_options,
    mock_get_index_doc_count,
    mock_cloudwatch_metrics_client,
    mock_sleep,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_get_index_doc_count.__name__ = "get_index_doc_count"
    # initial count, a stale count before the index refreshes, then the refreshed count
    mock_get_index_doc_count.side_effect = [100, 100, 105]
    mock_bulk_index.return_value = {"created": 5, "updated": 0, "errors": 0, "total": 5}
    mock_bulk_delete.return_value = {"deleted": 0, "errors": 0, "total": 0}
    mock_validate_bulk_cli_options.return_value = "alma"

    result = runner.invoke(
        main,
        [
            "bulk-update",
            "--source",
            "alma",
            "--run-date",
            "2024-12-01",
            "--run-id",
            "abc123",
            "tests/fixtures/dataset",
        ],
    )
    assert result.exit_code == EXIT_CODES["success"]
    assert mock_get_index_doc_count.call_count == 3  # noqa: PLR2004
    mock_sleep.assert_called_once()
    published_metric = (
        mock_cloudwatch_metrics_client.return_value.publish_metric.call_args
    )
    assert published_metric.kwargs["metric"].value == 105  # noqa: PLR2004


@pytest.mark.parametrize(
    "bulk_update_return",
    [
        {"updated": 1, "errors": 0, "total": 1},
        {"updated": 0, "errors": 1, "total": 1},
    ],
)
@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_update")
def test_bulk_update_embeddings_logs_complete(
    mock_bulk_update,
    mock_validate_bulk_cli_options,
    bulk_update_return,
    caplog,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_bulk_update.return_value = bulk_update_return
    mock_validate_bulk_cli_options.return_value = "libguides"

    result = runner.invoke(
        main,
        [
            "bulk-update-embeddings",
            "--source",
            "libguides",
            "--run-id",
            "85cfe316-089c-4639-a5af-c861a7321493",
            "tests/fixtures/dataset",
        ],
    )

    assert result.exit_code == EXIT_CODES["success"]
    assert (
        f"Bulk update with embeddings complete: {json.dumps(mock_bulk_update())}"
        in caplog.text
    )


@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_update")
def test_bulk_update_embeddings_exit_bulk_operation_error(
    mock_bulk_update, mock_validate_bulk_cli_options, caplog, monkeypatch, runner
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_bulk_update.side_effect = BulkActionError(
        action="update", record="alma:0", index="index", status=400, error="exception"
    )
    mock_validate_bulk_cli_options.return_value = "libguides"

    result = runner.invoke(
        main,
        [
            "bulk-update-embeddings",
            "--source",
            "libguides",
            "--run-id",
            "85cfe316-089c-4639-a5af-c861a7321493",
            "tests/fixtures/dataset",
        ],
    )
    assert result.exit_code == EXIT_CODES["error"]
    assert "Bulk update with embeddings failed" in caplog.text


@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_update")
def test_bulk_update_embeddings_source_only_logs_complete(
    mock_bulk_update,
    mock_validate_bulk_cli_options,
    caplog,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    bulk_update_return = {"updated": 1, "errors": 0, "total": 1}
    mock_bulk_update.return_value = bulk_update_return
    mock_validate_bulk_cli_options.return_value = "libguides"

    result = runner.invoke(
        main,
        [
            "bulk-update-embeddings",
            "--source",
            "libguides",
            "tests/fixtures/dataset",
        ],
    )

    assert result.exit_code == EXIT_CODES["success"]
    assert (
        f"Bulk update with embeddings complete: {json.dumps(bulk_update_return)}"
        in caplog.text
    )


@pytest.mark.parametrize(
    "bulk_update_return",
    [
        {"updated": 1, "errors": 0, "total": 1},
        {"updated": 0, "errors": 1, "total": 1},
    ],
)
@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_update")
def test_bulk_update_fulltexts_logs_complete(
    mock_bulk_update,
    mock_validate_bulk_cli_options,
    bulk_update_return,
    caplog,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_bulk_update.return_value = bulk_update_return
    mock_validate_bulk_cli_options.return_value = "libguides"

    result = runner.invoke(
        main,
        [
            "bulk-update-fulltexts",
            "--source",
            "libguides",
            "--run-id",
            "85cfe316-089c-4639-a5af-c861a7321493",
            "tests/fixtures/dataset",
        ],
    )

    assert result.exit_code == EXIT_CODES["success"]
    assert (
        f"Bulk update with fulltexts complete: {json.dumps(mock_bulk_update())}"
        in caplog.text
    )


@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_update")
def test_bulk_update_fulltexts_exit_bulk_operation_error(
    mock_bulk_update, mock_validate_bulk_cli_options, caplog, monkeypatch, runner
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_bulk_update.side_effect = BulkActionError(
        action="update", record="alma:0", index="index", status=400, error="exception"
    )
    mock_validate_bulk_cli_options.return_value = "libguides"

    result = runner.invoke(
        main,
        [
            "bulk-update-fulltexts",
            "--source",
            "libguides",
            "--run-id",
            "85cfe316-089c-4639-a5af-c861a7321493",
            "tests/fixtures/dataset",
        ],
    )
    assert result.exit_code == EXIT_CODES["error"]
    assert "Bulk update with fulltexts failed" in caplog.text


@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_update")
def test_bulk_update_fulltexts_source_only_logs_complete(
    mock_bulk_update,
    mock_validate_bulk_cli_options,
    caplog,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    bulk_update_return = {"updated": 1, "errors": 0, "total": 1}
    mock_bulk_update.return_value = bulk_update_return
    mock_validate_bulk_cli_options.return_value = "libguides"

    result = runner.invoke(
        main,
        [
            "bulk-update-fulltexts",
            "--source",
            "libguides",
            "tests/fixtures/dataset",
        ],
    )

    assert result.exit_code == EXIT_CODES["success"]
    assert (
        f"Bulk update with fulltexts complete: {json.dumps(bulk_update_return)}"
        in caplog.text
    )


@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_update")
def test_bulk_update_fulltexts_uses_default_join_batch_size(
    mock_bulk_update, mock_validate_bulk_cli_options, caplog, monkeypatch, runner
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    monkeypatch.delenv("FULLTEXTS_TDA_DUCKDB_JOIN_BATCH_SIZE", raising=False)
    mock_bulk_update.return_value = {"updated": 1, "errors": 0, "total": 1}
    mock_validate_bulk_cli_options.return_value = "libguides"

    result = runner.invoke(
        main,
        ["bulk-update-fulltexts", "--source", "libguides", "tests/fixtures/dataset"],
    )

    assert result.exit_code == EXIT_CODES["success"]
    assert "Using TDA DuckDB join batch size: 1000" in caplog.text


@patch("tim.cli.validate_bulk_cli_options")
@patch("tim.opensearch.bulk_update")
def test_bulk_update_fulltexts_join_batch_size_env_var_override(
    mock_bulk_update, mock_validate_bulk_cli_options, caplog, monkeypatch, runner
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    monkeypatch.setenv("FULLTEXTS_TDA_DUCKDB_JOIN_BATCH_SIZE", "500")
    mock_bulk_update.return_value = {"updated": 1, "errors": 0, "total": 1}
    mock_validate_bulk_cli_options.return_value = "libguides"

    result = runner.invoke(
        main,
        ["bulk-update-fulltexts", "--source", "libguides", "tests/fixtures/dataset"],
    )

    assert result.exit_code == EXIT_CODES["success"]
    assert "Using TDA DuckDB join batch size: 500" in caplog.text


@patch("tim.opensearch.create_index")
@patch("tim.opensearch.promote_index")
@patch("tim.opensearch.get_index_aliases")
@patch("tim.opensearch.bulk_update")
@patch("tim.opensearch.bulk_index")
def test_reindex_source_success(
    mock_bulk_index,
    mock_bulk_update,
    mock_get_index_aliases,
    mock_promote_index,
    mock_create_index,
    caplog,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_get_index_aliases.return_value = ["alma", "all-current", "timdex"]
    mock_bulk_index.return_value = {
        "created": 1000,
        "updated": 0,
        "errors": 0,
        "total": 1000,
    }
    mock_bulk_update.return_value = {
        "updated": 10,
        "errors": 0,
        "total": 10,
    }

    with patch("tim.cli._publish_index_doc_count_metric"):
        result = runner.invoke(
            main,
            [
                "reindex-source",
                "--source",
                "alma",
                "tests/fixtures/dataset",
            ],
        )
    assert result.exit_code == EXIT_CODES["success"]
    assert (
        "Reindex source complete: "
        f'{{"index": {json.dumps(mock_bulk_index())}' in caplog.text
    )


@patch("tim.opensearch.create_index")
@patch("tim.opensearch.promote_index")
@patch("tim.opensearch.get_index_aliases")
@patch("tim.opensearch.bulk_update")
@patch("tim.opensearch.bulk_index")
def test_reindex_source_skip_embeddings(
    mock_bulk_index,
    mock_bulk_update,
    mock_get_index_aliases,
    mock_promote_index,
    mock_create_index,
    caplog,
    monkeypatch,
    runner,
):
    monkeypatch.delenv("TIMDEX_OPENSEARCH_ENDPOINT", raising=False)
    mock_get_index_aliases.return_value = ["alma", "all-current", "timdex"]
    mock_bulk_index.return_value = {
        "created": 1000,
        "updated": 0,
        "errors": 0,
        "total": 1000,
    }

    with patch("tim.cli._publish_index_doc_count_metric"):
        result = runner.invoke(
            main,
            [
                "reindex-source",
                "--source",
                "alma",
                "--skip-embeddings",
                "tests/fixtures/dataset",
            ],
        )
    assert result.exit_code == EXIT_CODES["success"]
    assert "Skipping embeddings update." in caplog.text
    mock_bulk_update.assert_not_called()


def test_validate_bulk_cli_options_neither_index_nor_source_passed(
    test_opensearch_client,
):
    with pytest.raises(
        UsageError, match=r"Must provide either an existing index name or a valid source."
    ):
        validate_bulk_cli_options(test_opensearch_client, None, None)


def test_validate_bulk_cli_options_index_and_source_passed(test_opensearch_client):
    with pytest.raises(
        UsageError,
        match=r"Only one of --index and --source options is allowed, not both.",
    ):
        validate_bulk_cli_options(test_opensearch_client, "index-name", "source-name")


@my_vcr.use_cassette("helpers/bulk_cli_nonexistent_index.yaml")
def test_validate_bulk_cli_options_nonexistent_index_passed(test_opensearch_client):
    with pytest.raises(
        BadParameter, match=r"Index 'wrong' does not exist in the cluster."
    ):
        validate_bulk_cli_options(test_opensearch_client, "wrong", None)


@my_vcr.use_cassette("helpers/bulk_cli_no_primary_index_for_source.yaml")
def test_validate_bulk_cli_options_no_primary_index_for_source(test_opensearch_client):
    with pytest.raises(
        BadParameter,
        match=(
            r"No index name was passed and there is no "
            r"primary-aliased index for source 'dspace'."
        ),
    ):
        validate_bulk_cli_options(test_opensearch_client, None, "dspace")
