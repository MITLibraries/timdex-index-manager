import json
import logging
import os
from datetime import timedelta
from time import perf_counter

import rich_click as click
from timdex_dataset_api import TIMDEXDataset
from timdex_dataset_api.dataset import TIMDEXDatasetConfig

from tim import errors, helpers
from tim import opensearch as tim_os
from tim.config import (
    FULLTEXTS_TDA_DUCKDB_JOIN_BATCH_SIZE,
    PRIMARY_ALIAS,
    VALID_SOURCES,
    configure_logger,
    configure_sentry,
)
from tim.errors import BulkActionError, RetryFailedWithUnexpectedError
from tim.utils.aws import CloudWatchMetricsClient, Metric

logger = logging.getLogger(__name__)

click.rich_click.COMMAND_GROUPS = {
    "tim": [
        {
            "name": "Get cluster-level information",
            "commands": ["ping", "indexes", "aliases"],
        },
        {
            "name": "Index management commands",
            "commands": ["create", "delete", "promote", "demote"],
        },
        {
            "name": "Bulk record processing commands",
            "commands": [
                "bulk-update",
                "bulk-update-embeddings",
                "bulk-update-fulltexts",
                "reindex-source",
            ],
        },
    ]
}


# Main command group


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "-u",
    "--url",
    envvar="TIMDEX_OPENSEARCH_ENDPOINT",
    default="localhost",
    help="The OpenSearch instance endpoint minus the http scheme, e.g. "
    "'search-timdex-env-1234567890.us-east-1.es.amazonaws.com'. If not provided, will "
    "attempt to get from the TIMDEX_OPENSEARCH_ENDPOINT environment variable. Defaults "
    "to 'localhost'.",
)
@click.option(
    "-v", "--verbose", is_flag=True, help="Pass to log at debug level instead of info"
)
@click.pass_context
def main(ctx: click.Context, url: str, *, verbose: bool) -> None:
    """TIM provides commands for interacting with OpenSearch indexes.

    For more details on a specific command, run tim COMMAND -h.
    """
    ctx.ensure_object(dict)
    ctx.obj["START_TIME"] = perf_counter()
    root_logger = logging.getLogger()
    logger.info(configure_logger(root_logger, verbose=verbose))
    logger.info(configure_sentry())
    ctx.obj["CLIENT"] = tim_os.configure_opensearch_client(url)
    logger.info("OpenSearch client configured for endpoint '%s'", url)


@main.result_callback()
@click.pass_context
def log_process_time(ctx: click.Context, _result: object, **_kwargs: dict) -> None:
    elapsed_time = perf_counter() - ctx.obj["START_TIME"]
    logger.info(
        "Total time to complete process: %s", str(timedelta(seconds=elapsed_time))
    )


# Cluster commands


@main.command()
@click.pass_context
def aliases(ctx: click.Context) -> None:
    """List OpenSearch aliases and their associated indexes.

    Find all aliases in the OpenSearch instance. For each alias, list the names of all
    indexes associated with that alias in alphabetical order.
    """
    click.echo(tim_os.get_formatted_aliases(ctx.obj["CLIENT"]))


@main.command()
@click.pass_context
def indexes(ctx: click.Context) -> None:
    """Display summary information about all indexes in the cluster.

    Prints all indexes in the cluster in alphabetical order by name. For each index,
    displays information including its status, health, number of documents, primary
    store size, total store size, UUID, primary shard count, and replica shard count.
    """
    click.echo(tim_os.get_formatted_indexes(ctx.obj["CLIENT"]))


@main.command()
@click.pass_context
def ping(ctx: click.Context) -> None:
    """Ping OpenSearch and display information about the cluster."""
    click.echo(tim_os.get_formatted_info(ctx.obj["CLIENT"]))


# Index commands


@main.command()
@click.option(
    "-i",
    "--index",
    callback=helpers.validate_index_name,  # type: ignore[arg-type]
    help="Optional name to use for new index, must use the convention "
    "'source-YYYY-MM-DDthh-mm-ss'.",
)
@click.option(
    "-s",
    "--source",
    type=click.Choice(VALID_SOURCES),
    help="Optional source to use for the new index name, must be a valid source from "
    "the configured sources list.",
)
@click.pass_context
def create(ctx: click.Context, index: str, source: str) -> None:
    """Create a new index in the cluster.

    Must provide either the index name or source option. If source is provided, will
    create an index named according to our convention with the source and a generated
    timestemp.

    Raises an error if an index with the provided index name already exists, or if the
    provided index name does not match the specified naming convention.
    """
    options = [index, source]
    if all(options):
        raise click.UsageError(
            "Only one of --index and --source options is allowed, not both."
        )
    if not any(options):
        raise click.UsageError("Must provide either a name or source for the new index.")
    if source:
        index = helpers.generate_index_name(source)
    try:
        new_index = tim_os.create_index(ctx.obj["CLIENT"], str(index))
    except errors.IndexExistsError as error:
        logger.error(error)  # noqa: TRY400
        raise click.Abort from error
    logger.info("Index '%s' created.", new_index)
    ctx.invoke(indexes)


@main.command()
@click.option(
    "-i",
    "--index",
    required=True,
    help="Name of the OpenSearch index to delete.",
)
@click.option(
    "-f",
    "--force",
    is_flag=True,
    help="Pass to disable user confirmation prompt.",
)
@click.pass_context
def delete(ctx: click.Context, index: str, *, force: bool) -> None:
    """Delete an index.

    Will prompt for confirmation before index deletion unless the --force option is
    passed (not recommended when using on production OpenSearch instances).
    """
    client = ctx.obj["CLIENT"]
    if force or helpers.confirm_action(
        f"Are you sure you want to delete index '{index}'?"
    ):
        tim_os.delete_index(client, index)
        click.echo(f"Index '{index}' deleted.")
        ctx.invoke(indexes)
    else:
        click.echo("Ok, index will not be deleted.")
        raise click.Abort


@main.command()
@click.option(
    "-i",
    "--index",
    required=True,
    help="Name of the OpenSearch index to demote.",
)
@click.pass_context
def demote(ctx: click.Context, index: str) -> None:
    """Demote an index from all its associated aliases.

    Will prompt for confirmation before index demotion if the index is associated with
    the primary alias, as it's very rare that we would want to demote an index from the
    primary alias without simultaneously promoting a different index for the source.
    """
    client = ctx.obj["CLIENT"]
    index_aliases = tim_os.get_index_aliases(client, index) or []
    if not index_aliases:
        click.echo(f"Index '{index}' has no aliases, please check aliases and try again.")
        raise click.Abort
    if PRIMARY_ALIAS in index_aliases and not helpers.confirm_action(
        f"Are you sure you want to demote index '{index}' from the primary alias "
        "without promoting another index for the source?",
    ):
        click.echo("Ok, index will not be demoted.")
        raise click.Abort
    for alias in index_aliases:
        tim_os.remove_alias(client, index, alias)
    click.echo(f"Index '{index}' demoted from aliases: {index_aliases}")
    ctx.invoke(aliases)


@main.command()
@click.option(
    "-i",
    "--index",
    required=True,
    help="Name of the OpenSearch index to promote.",
)
@click.option(
    "-a",
    "--alias",
    multiple=True,
    help="Alias to promote the index to in addition to the primary alias. May "
    "be repeated to promote the index to multiple aliases at once.",
)
@click.pass_context
def promote(ctx: click.Context, index: str, alias: list[str]) -> None:
    """Promote index as the primary alias and add it to any additional provided aliases.

    This command promotes an index to the primary alias, any alias that already has an
    index for the same source, and any additional alias(es) passed to the command. If
    there is already an index for the source in any alias it is promoted to, the
    existing index will be demoted.

    This action is atomic.
    """
    client = ctx.obj["CLIENT"]
    tim_os.promote_index(client, index, extra_aliases=alias)
    logger.info(
        "Index promoted. Current aliases for index '%s': %s",
        index,
        tim_os.get_index_aliases(client, index),
    )
    ctx.invoke(aliases)


# Bulk record processing commands


@main.command()
@click.option(
    "-i",
    "--index",
    help="Name of the index on which to perform bulk indexing and deletion.",
)
@click.option(
    "-s",
    "--source",
    type=click.Choice(VALID_SOURCES),
    help="Source whose primary-aliased index to bulk index records into.",
)
@click.option("-d", "--run-date", help="Run date, formatted as YYYY-MM-DD.")
@click.option("-rid", "--run-id", help="Run ID.")
@click.argument("dataset_path", type=click.Path())
@click.pass_context
def bulk_update(
    ctx: click.Context,
    index: str,
    source: str,
    run_date: str,
    run_id: str,
    dataset_path: str,
) -> None:
    """Bulk update records for an index.

    Must provide either the name of an existing index in the cluster or a valid source.
    If source is provided, it will perform indexing and/or deletion of records for
    the primary-aliased index for the source.

    The method will read transformed records from a TIMDEXDataset
    located at dataset_path using the 'timdex-dataset-api' library. The dataset
    is filtered by run date and run ID.

    Logs an error and aborts if the provided index doesn't exist in the cluster.
    """
    client = ctx.obj["CLIENT"]
    index = validate_bulk_cli_options(client, index, source)

    logger.info(f"Bulk updating records from dataset '{dataset_path}' into '{index}'")

    index_results = {"created": 0, "updated": 0, "errors": 0, "total": 0}
    delete_results = {"deleted": 0, "errors": 0, "total": 0}

    td = TIMDEXDataset(location=dataset_path)

    # get doc counts for index before any actions
    index_initial_doc_count = None
    get_index_doc_count_with_retry = helpers.retry()(tim_os.get_index_doc_count)
    try:
        index_initial_doc_count = get_index_doc_count_with_retry(client, index)
        logger.info(f"Initial doc count for index '{index}': {index_initial_doc_count}")
    except (RetryFailedWithUnexpectedError, TimeoutError):
        logger.warning(f"Could not determine initial doc count for index {index}.")

    # bulk index records
    records_to_index = td.records.read_transformed_records_iter(
        run_date=run_date,
        run_id=run_id,
        action="index",
    )
    try:
        index_results.update(tim_os.bulk_index(client, index, records_to_index))
    except (BulkActionError, RetryFailedWithUnexpectedError, TimeoutError) as exception:
        logger.error(f"Bulk indexing failed: {exception}")  # noqa: TRY400
        ctx.exit(1)

    # bulk delete records
    records_to_delete = td.records.read_dicts_iter(
        columns=["timdex_record_id"],
        run_date=run_date,
        run_id=run_id,
        action="delete",
    )
    delete_results.update(tim_os.bulk_delete(client, index, records_to_delete))

    # get current doc count for index after bulk index and delete; newly created
    # records add to the count, updated records replace existing documents
    if index_initial_doc_count is not None:
        _publish_index_doc_count_metric(
            client,
            index,
            expected_count=(
                index_initial_doc_count
                + index_results["created"]
                - delete_results["deleted"]
            ),
        )
    else:
        logger.warning(
            "'Index Doc Count' metric may be inaccurate without initial doc count"
        )
        _publish_index_doc_count_metric(client, index)

    summary_results = {"index": index_results, "delete": delete_results}
    logger.info(f"Bulk update complete: {json.dumps(summary_results)}")


# Bulk update existing records with embeddings commands


@main.command()
@click.option(
    "-i",
    "--index",
    help="Name of the index where the bulk update to add embeddings is performed.",
)
@click.option(
    "-s",
    "--source",
    type=click.Choice(VALID_SOURCES),
    help=(
        "Source whose primary-aliased index will receive the bulk updated records with "
        "embeddings.  If --run-id is not passed, all current embeddings for this source "
        "will be used."
    ),
)
@click.option(
    "-rid",
    "--run-id",
    help="Limit to embeddings for a specific TIMDEX ETL run.",
)
@click.argument("dataset_path", type=click.Path())
@click.pass_context
def bulk_update_embeddings(
    ctx: click.Context,
    index: str,
    source: str,
    run_id: str,
    dataset_path: str,
) -> None:
    """Bulk update existing records with vector embeddings for an index.

    Must provide either the name of an existing index in the cluster or a valid source.
    If source is provided, it will update existing records for the primary-aliased
    index for the source. If the provided index doesn't exist in the cluster, the
    method will log an error and abort.

    The method will read vector embeddings from a TIMDEXDataset
    located at dataset_path using the 'timdex-dataset-api' library. The dataset
    is filtered by run ID.
    """
    client = ctx.obj["CLIENT"]
    index = validate_bulk_cli_options(client, index, source)

    logger.info(
        f"Bulk updating records with embeddings from dataset '{dataset_path}' "
        f"into '{index}'"
    )

    td = TIMDEXDataset(location=dataset_path)

    # read embeddings for a specific run
    if run_id:
        embeddings = td.embeddings.read_dicts_iter(
            table="current_run_embeddings",
            columns=[
                "timdex_record_id",
                "embedding_strategy",
                "embedding_object",
            ],
            run_id=run_id,
            action="index",
        )
    # default: read current embeddings for a source
    else:
        embeddings = td.embeddings.read_dicts_iter(
            table="current_embeddings",
            source=source,
            columns=[
                "timdex_record_id",
                "embedding_strategy",
                "embedding_object",
            ],
            action="index",
        )

    embeddings_to_index = helpers.format_embeddings(embeddings)

    try:
        update_results = tim_os.bulk_update(client, index, embeddings_to_index)
        logger.info(f"Bulk update with embeddings complete: {json.dumps(update_results)}")
    except (BulkActionError, RetryFailedWithUnexpectedError, TimeoutError) as exception:
        logger.error(f"Bulk update with embeddings failed: {exception}")  # noqa: TRY400
        ctx.exit(1)


@main.command()
@click.option(
    "-i",
    "--index",
    help="Name of the index where the bulk update to add embeddings is performed.",
)
@click.option(
    "-s",
    "--source",
    type=click.Choice(VALID_SOURCES),
    help=(
        "Source whose primary-aliased index will receive the bulk updated records with "
        "embeddings.  If --run-id is not passed, all current embeddings for this source "
        "will be used."
    ),
)
@click.option(
    "-rid",
    "--run-id",
    help="Limit to embeddings for a specific TIMDEX ETL run.",
)
@click.argument("dataset_path", type=click.Path())
@click.pass_context
def bulk_update_fulltexts(
    ctx: click.Context,
    index: str,
    source: str,
    run_id: str,
    dataset_path: str,
) -> None:
    """Bulk update existing records with fulltexts for an index.

    Must provide either the name of an existing index in the cluster or a valid source.
    If source is provided, it will update existing records for the primary-aliased
    index for the source. If the provided index doesn't exist in the cluster, the
    method will log an error and abort.

    The method will read fulltexts from a TIMDEXDataset located at dataset_path using
    the 'timdex-dataset-api' library. The dataset is filtered by run ID.
    """
    client = ctx.obj["CLIENT"]
    index = validate_bulk_cli_options(client, index, source)

    logger.info(
        f"Bulk updating records with fulltexts from dataset '{dataset_path}' "
        f"into '{index}'"
    )

    td = TIMDEXDataset(
        location=dataset_path,
        config=TIMDEXDatasetConfig(
            duckdb_join_batch_size=int(
                os.getenv(
                    "FULLTEXTS_TDA_DUCKDB_JOIN_BATCH_SIZE",
                    FULLTEXTS_TDA_DUCKDB_JOIN_BATCH_SIZE,
                )
            )
        ),
    )
    logger.info(f"Using TDA DuckDB join batch size: {td.config.duckdb_join_batch_size}")

    # read fulltexts for a specific run
    if run_id:
        read_kwargs = {
            "table": "current_run_fulltexts",
            "columns": [
                "timdex_record_id",
                "fulltext",
            ],
            "run_id": run_id,
            "action": "index",
        }

    # default: read current fulltexts for a source
    else:
        read_kwargs = {
            "table": "current_fulltexts",
            "source": source,
            "columns": [
                "timdex_record_id",
                "fulltext",
            ],
            "action": "index",
        }

    fulltexts = td.fulltexts.read_dicts_iter(**read_kwargs)

    fulltexts_to_index = helpers.format_fulltexts(fulltexts)

    try:
        update_results = tim_os.bulk_update(client, index, fulltexts_to_index)
        logger.info(f"Bulk update with fulltexts complete: {json.dumps(update_results)}")
    except (BulkActionError, RetryFailedWithUnexpectedError, TimeoutError) as exception:
        logger.error(f"Bulk update with fulltexts failed: {exception}")  # noqa: TRY400
        ctx.exit(1)


@main.command()
@click.option(
    "-s",
    "--source",
    type=click.Choice(VALID_SOURCES),
    required=True,
    help="TIMDEX Source to fully reindex in Opensearch.",
)
@click.option(
    "-a",
    "--alias",
    multiple=True,
    help="Alias to promote the index to in addition to the primary alias. May "
    "be repeated to promote the index to multiple aliases at once.",
)
@click.option(
    "--skip-embeddings",
    is_flag=True,
    default=False,
    help="Skip the secondary update of documents with embeddings.",
)
@click.argument(
    "dataset_path",
    type=click.Path(),
    help="Location of TIMDEX parquet dataset from which transformed records are read."
    "This value can be a local filepath or an S3 URI.",
)
@click.pass_context
def reindex_source(
    ctx: click.Context,
    source: str,
    alias: tuple[str],
    skip_embeddings: bool,  # noqa: FBT001
    dataset_path: str,
) -> None:
    """Perform a full refresh for a source in Opensearch for all current records.

    This CLI command performs the following:
        1. creates a new index for the source
        2. promotes this index as the primary for the source alias and add to any other
        aliases passed (e.g. 'timdex')
        3. bulk index current records from the parquet dataset to the index
        4. bulk update current embeddings (if any) from the parquet dataset to the index

    The net effect is a full refresh for a source in Opensearch, ensuring only current,
    non-deleted versions of records are used from the parquet dataset.
    """
    client = ctx.obj["CLIENT"]

    # create new index
    index = helpers.generate_index_name(source)
    new_index = tim_os.create_index(ctx.obj["CLIENT"], str(index))
    logger.info("Index '%s' created.", new_index)

    # promote index
    aliases = [source, *list(alias)]
    tim_os.promote_index(client, index, extra_aliases=aliases)
    logger.info(
        "Index promoted. Current aliases for index '%s': %s",
        index,
        tim_os.get_index_aliases(client, index),
    )

    # reindex current records from source
    td = TIMDEXDataset(location=dataset_path)

    # bulk index records
    logger.info("Reindexing records.")
    index_results = {"created": 0, "updated": 0, "errors": 0, "total": 0}
    records_to_index = td.records.read_transformed_records_iter(
        table="current_records",
        source=source,
        action="index",
    )
    try:
        index_results.update(tim_os.bulk_index(client, index, records_to_index))
    except (BulkActionError, RetryFailedWithUnexpectedError, TimeoutError) as exception:
        logger.error(f"Bulk indexing failed: {exception}")  # noqa: TRY400
        ctx.exit(1)

    # bulk index embeddings
    update_results = {"updated": 0, "errors": 0, "total": 0}
    if skip_embeddings:
        logger.info("Skipping embeddings update.")
    else:
        logger.info("Reindexing embeddings.")
        embeddings = td.embeddings.read_dicts_iter(
            table="current_embeddings",
            columns=[
                "timdex_record_id",
                "embedding_strategy",
                "embedding_object",
            ],
            source=source,
            action="index",
        )
        embeddings_to_index = helpers.format_embeddings(embeddings)
        try:
            update_results.update(tim_os.bulk_update(client, index, embeddings_to_index))
        except (
            BulkActionError,
            RetryFailedWithUnexpectedError,
            TimeoutError,
        ) as exception:
            logger.error(  # noqa: TRY400
                f"Bulk update with embeddings failed: {exception}"
            )
            ctx.exit(1)

    # get current doc count for index after bulk index and update
    _publish_index_doc_count_metric(
        client, index, expected_count=index_results["created"]
    )

    summary_results = {"index": index_results, "update": update_results}
    logger.info(f"Reindex source complete: {json.dumps(summary_results)}")


def _publish_index_doc_count_metric(
    client: tim_os.OpenSearch, index: str, expected_count: int | None = None
) -> None:
    """Publish 'Index Doc Count' metric to CloudWatch.

    This method relies on a retryable `get_index_doc_count()` method.
    If `expected_count` is set, the method will set an `until_condition` as
    part of the retry, which will instruct TIM to retry query of document
    counts until the count == `expected_count`.
    """
    cloudwatch_metrics_client = CloudWatchMetricsClient()

    # set retry on get_index_doc_count
    if expected_count is not None:
        get_index_doc_count_with_retry = helpers.retry(
            until_condition=lambda count: count == expected_count
        )(tim_os.get_index_doc_count)
    else:
        get_index_doc_count_with_retry = helpers.retry()(tim_os.get_index_doc_count)

    try:
        index_doc_count = get_index_doc_count_with_retry(client, index)
    except (RetryFailedWithUnexpectedError, TimeoutError):
        logger.warning(
            f"Could not determine doc count for index {index};"
            f"cannot publish 'Index Doc Count' metric."
        )
    else:
        cloudwatch_metrics_client.publish_metric(
            metric=Metric(
                name="Index Doc Count",
                value=index_doc_count,
                unit="Count",
                dimensions=[{"index": index}],
            ),
            namespace="Timdex",
        )


def validate_bulk_cli_options(
    client: tim_os.OpenSearch,
    index: str | None,
    source: str,
) -> str:
    options = [index, source]
    if all(options):
        message = "Only one of --index and --source options is allowed, not both."
        raise click.UsageError(message)
    if not any(options):
        message = "Must provide either an existing index name or a valid source."
        raise click.UsageError(message)
    if index and not client.indices.exists(index):
        message = f"Index '{index}' does not exist in the cluster."
        raise click.BadParameter(message)
    if source:
        index = tim_os.get_primary_index_for_source(client, source)
    if not index:
        message = (
            "No index name was passed and there is no primary-aliased index for "
            f"source '{source}'."
        )
        raise click.BadParameter(message)
    return index
