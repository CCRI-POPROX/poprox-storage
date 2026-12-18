import logging
from collections.abc import Iterable
from datetime import datetime
from functools import wraps
from typing import get_type_hints
from uuid import UUID, uuid4

from smart_open import open as smart_open

logger = logging.getLogger(__name__)


def inject_s3_repos(handler):
    @wraps(handler)
    def wrapper(event, context):
        params: dict[str, type] = get_type_hints(handler)
        # remove event, context, and return type if they were annotated.
        params.pop("event", None)
        params.pop("context", None)
        params.pop("return", None)

        repos = dict()
        for param, class_obj in params.items():
            if class_obj in S3Repository._repository_types:
                repos[param] = class_obj()

        return handler(event, context, **repos)

    return wrapper


class S3Repository:
    _repository_types = set()

    def __init__(self, bucket_name):
        self.bucket_name: str = bucket_name

    def __init_subclass__(cls, *args, **kwargs):
        """
        Gets called once for each loaded class that sub-classes S3Repository
        """

        cls._repository_types.add(cls)

    def fetch_file_contents(self, key):
        load_path = f"s3://{self.bucket_name}/{key}"

        with smart_open(load_path, "r") as f:
            return f.read()

    def _filesystem(self):
        """The pyarrow filesystem parquet files are written to (overridable in tests)."""
        from pyarrow import fs

        return fs.S3FileSystem(region="us-east-1")

    @staticmethod
    def _parquet_file_name(file_prefix: str, start_time: datetime | None = None) -> str:
        start_time = start_time or datetime.now()
        return f"{file_prefix}_{start_time.strftime('%Y%m%d-%H%M%S')}.parquet"

    @staticmethod
    def _flatten_records(records: list[dict]) -> list[dict]:
        """
        Flatten records, converting:
        - UUIDs in keys to strings
        - nested dicts in values to JSON strings
        """
        import json

        flattened_records = []
        for record in records:
            flattened_record = {}
            for key, value in record.items():
                if isinstance(key, UUID):
                    record_key = str(key)
                else:
                    record_key = key

                if isinstance(value, dict):
                    nested_dict = {}
                    for nested_key, nested_value in value.items():
                        if isinstance(nested_key, UUID):
                            nested_dict[str(nested_key)] = nested_value
                        else:
                            nested_dict[nested_key] = nested_value
                    flattened_record[record_key] = json.dumps(nested_dict)  # Convert dict to JSON string
                else:
                    flattened_record[record_key] = value
            flattened_records.append(flattened_record)
        return flattened_records

    @staticmethod
    def _infer_schema(flattened_records: list[dict]):
        """
        Infer a pyarrow schema from the first non-null value of each key.

        Keys whose values are null in every record are kept as nullable string columns
        rather than silently dropped, so a column doesn't disappear from an export just
        because no row in this particular window happened to have a value for it.
        """
        import pyarrow as pa

        all_fields = {}
        for record in flattened_records:
            for key, value in record.items():
                if all_fields.get(key) is not None:
                    continue
                if value is None:
                    all_fields.setdefault(key, None)
                    continue
                if isinstance(value, str):
                    all_fields[key] = pa.string()
                elif isinstance(value, bool):
                    all_fields[key] = pa.bool_()
                elif isinstance(value, int):
                    all_fields[key] = pa.int64()
                elif isinstance(value, float):
                    all_fields[key] = pa.float64()
                elif isinstance(value, datetime):
                    all_fields[key] = pa.timestamp("us")
                else:
                    all_fields[key] = pa.string()  # fallback as string

        return pa.schema([pa.field(key, field_type or pa.string()) for key, field_type in all_fields.items()])

    def _write_records_as_parquet(
        self,
        records: list[dict],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        import pyarrow as pa
        import pyarrow.parquet as pq

        file_name = self._parquet_file_name(file_prefix, start_time)

        flattened_records = self._flatten_records(records)

        # Define a schema that includes all possible fields
        schema = self._infer_schema(flattened_records)
        arrow_table = pa.Table.from_pylist(flattened_records, schema=schema)

        with self._filesystem().open_output_stream(f"{bucket_name}/{file_name}") as file_:
            pq.write_table(arrow_table, file_)

        return file_name

    def _write_batches_as_parquet(
        self,
        batches: Iterable[list[dict]],
        schema,
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ) -> tuple[str, int]:
        """
        Stream record batches into a single parquet file with a fixed schema.

        Only one batch is held in memory at a time, so this is suitable for tables
        (like impressions) that are too large to materialize as one list of records.
        An empty iterator still produces a valid parquet file with the given schema.

        Returns the file name and the number of rows written.
        """
        import pyarrow as pa
        import pyarrow.parquet as pq

        file_name = self._parquet_file_name(file_prefix, start_time)
        final_path = f"{bucket_name}/{file_name}"
        # Stage to a non-.parquet key so a mid-stream failure (or hard kill) never
        # leaves a valid-looking truncated Parquet file at the final key.
        temp_path = f"{bucket_name}/{file_prefix}.partial-{uuid4().hex}"
        filesystem = self._filesystem()
        num_rows = 0
        stream_opened = False

        try:
            with filesystem.open_output_stream(temp_path) as file_:
                stream_opened = True
                with pq.ParquetWriter(file_, schema) as writer:
                    for batch in batches:
                        if not batch:
                            continue
                        table = pa.Table.from_pylist(self._flatten_records(batch), schema=schema)
                        writer.write_table(table)
                        num_rows += table.num_rows
                    if num_rows == 0:
                        writer.write_table(schema.empty_table())
            filesystem.copy_file(temp_path, final_path)
        finally:
            if stream_opened:
                try:
                    filesystem.delete_file(temp_path)
                except OSError:
                    logger.warning("Failed to delete temporary export object %s", temp_path)

        return file_name, num_rows
