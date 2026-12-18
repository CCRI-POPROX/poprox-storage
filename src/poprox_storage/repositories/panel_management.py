from datetime import datetime
from typing import List
from uuid import UUID

from poprox_concepts.domain import Account, Click, ConsentLog, Newsletter, Subscription, WebLogin
from poprox_storage.concepts.experiment import Assignment
from poprox_storage.repositories.data_stores.s3 import S3Repository


class S3PanelManagementRepository(S3Repository):
    def store_accounts_as_parquet(
        self,
        accounts: List[Account],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        records = convert_accounts_to_records(accounts)
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time)

    def store_newsletters_as_parquet(
        self,
        newsletters: List[Newsletter],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        records = convert_newsletters_to_records(newsletters)
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time)

    def store_web_logins_as_parquet(
        self,
        logins: List[WebLogin],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        records = convert_logins_to_records(logins)
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time)

    def store_clicks_as_parquet(
        self,
        clicks_by_account: dict[UUID, list[Click]],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        import pyarrow as pa

        records = convert_clicks_to_records(clicks_by_account)
        schema = pa.schema(
            [
                ("account_id", pa.string()),
                ("newsletter_id", pa.string()),
                ("impression_id", pa.string()),
                ("article_id", pa.string()),
                ("created_at", pa.timestamp("us")),
            ]
        )
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time, schema=schema)

    def store_expt_assignments_as_parquet(
        self,
        assignments: list[Assignment],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        records = convert_assignments_to_records(assignments)
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time)

    def store_subscriptions_as_parquet(
        self,
        subscriptions: list[Subscription],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        import pyarrow as pa

        records = convert_subscriptions_to_records(subscriptions)
        schema = pa.schema(
            [
                ("subscription_id", pa.string()),
                ("account_id", pa.string()),
                ("started", pa.timestamp("us")),
                ("ended", pa.timestamp("us")),
            ]
        )
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time, schema=schema)

    def store_consent_logs_as_parquet(
        self,
        consent_logs: list[ConsentLog],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        import pyarrow as pa

        records = convert_consent_logs_to_records(consent_logs)
        schema = pa.schema(
            [
                ("consent_log_id", pa.string()),
                ("account_id", pa.string()),
                ("document_name", pa.string()),
                ("created_at", pa.timestamp("us")),
                ("ended", pa.timestamp("us")),
            ]
        )
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time, schema=schema)


def convert_accounts_to_records(accounts: List[Account]) -> List[dict]:
    records = []
    for acct in accounts:
        records.append(
            {
                "account_id": str(acct.account_id),
                "internal": int(acct.internal),
                "external": int(acct.external),
                "status": acct.status,
                "source": acct.source,
                "subsource": acct.subsource,
                "created_at": acct.created_at,
            }
        )
    return records


def convert_newsletters_to_records(newsletters: List[Newsletter]) -> List[dict]:
    records = []
    for nl in newsletters:
        records.append(
            {
                "newsletter_id": str(nl.newsletter_id),
                "account_id": str(nl.account_id),
                "created_at": nl.created_at,
            }
        )
    return records


def convert_logins_to_records(logins: List[WebLogin]) -> List[dict]:
    records = []
    for login in logins:
        records.append(
            {
                "account_id": str(login.account_id),
                "newsletter_id": str(login.newsletter_id) if login.newsletter_id else None,
                "endpoint": login.endpoint,
                "created_at": login.created_at,
            }
        )
    return records


def convert_clicks_to_records(clicks_by_accounts: dict[UUID, list[Click]]) -> List[dict]:
    """
    Flatten raw clicks, one row per click.

    `article_id` and `impression_id` are kept so clicks can be joined to the article and to
    the impression (position, section) that was clicked.
    """
    records = []
    for account_id, clicks in clicks_by_accounts.items():
        for click in clicks:
            record = {
                "account_id": str(account_id),
                "newsletter_id": str(click.newsletter_id) if click.newsletter_id else None,
                "impression_id": str(click.impression_id) if click.impression_id else None,
                "article_id": str(click.article_id) if click.article_id else None,
                "created_at": click.timestamp,
            }
            records.append(record)
    return records


def convert_assignments_to_records(assignments: list[Assignment]) -> list[dict]:
    records = []
    for assignment in assignments:
        records.append(
            {
                "assignment_id": str(assignment.assignment_id),
                "account_id": str(assignment.account_id),
                "group_id": str(assignment.group_id),
                "opted_out": int(assignment.opted_out),
            }
        )
    return records


def convert_subscriptions_to_records(subscriptions: list[Subscription]) -> list[dict]:
    records = []
    for subscription in subscriptions:
        records.append(
            {
                "subscription_id": str(subscription.subscription_id),
                "account_id": str(subscription.account_id),
                "started": subscription.started,
                "ended": subscription.ended,
            }
        )
    return records


def convert_consent_logs_to_records(consent_logs: list[ConsentLog]) -> list[dict]:
    records = []
    for consent_log in consent_logs:
        records.append(
            {
                "consent_log_id": str(consent_log.consent_log_id),
                "account_id": str(consent_log.account_id),
                "document_name": consent_log.document_name,
                "created_at": consent_log.created_at,
                "ended": consent_log.ended_at,
            }
        )
    return records
