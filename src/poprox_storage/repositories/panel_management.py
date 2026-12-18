from collections.abc import Iterable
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
        filtered_clicks_by_account: dict[UUID, list[Click]] | None = None,
    ):
        records = convert_clicks_to_records(clicks_by_account, filtered_clicks_by_account)
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time)

    def store_newsletter_summaries_as_parquet(
        self,
        summaries: list[dict],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        records = convert_newsletter_summaries_to_records(summaries)
        return self._write_batches_as_parquet(
            [records], newsletter_summary_schema(), bucket_name, file_prefix, start_time
        )

    def store_impressions_as_parquet(
        self,
        impression_batches: Iterable[list[dict]],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ) -> tuple[str, int]:
        """Stream impression rows (as yielded by `DbNewsletterRepository.iter_impressions_between`)."""
        batches = (convert_impressions_to_records(batch) for batch in impression_batches)
        return self._write_batches_as_parquet(batches, impression_schema(), bucket_name, file_prefix, start_time)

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
        records = convert_subscriptions_to_records(subscriptions)
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time)

    def store_consent_logs_as_parquet(
        self,
        consent_logs: list[ConsentLog],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        records = convert_consent_logs_to_records(consent_logs)
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time)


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


def _click_key(click: Click) -> tuple:
    return (click.newsletter_id, click.article_id, click.impression_id, click.timestamp)


def convert_clicks_to_records(
    clicks_by_accounts: dict[UUID, list[Click]],
    filtered_clicks_by_account: dict[UUID, list[Click]] | None = None,
) -> List[dict]:
    """
    Flatten raw clicks, one row per click.

    If `filtered_clicks_by_account` (e.g. the output of `filter_click_histories()`) is given,
    every row also gets a `passes_click_filter` flag, so analysts keep the raw clicks and can
    still exclude double clicks and inhumanly fast click bursts (link scanners).
    """
    kept = None
    if filtered_clicks_by_account is not None:
        kept = {
            (account_id, *_click_key(click))
            for account_id, clicks in filtered_clicks_by_account.items()
            for click in clicks
        }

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
            if kept is not None:
                record["passes_click_filter"] = (account_id, *_click_key(click)) in kept
            records.append(record)
    return records


def newsletter_summary_schema():
    """Fixed parquet schema for newsletter summaries (pyarrow is imported lazily, like in S3Repository)."""
    import pyarrow as pa

    return pa.schema(
        [
            pa.field("newsletter_id", pa.string()),
            pa.field("account_id", pa.string()),
            pa.field("created_at", pa.timestamp("us")),
            pa.field("treatment_id", pa.string()),
            pa.field("experience_id", pa.string()),
            pa.field("recommender_name", pa.string()),
            pa.field("recommender_version", pa.string()),
            pa.field("newsletter_feedback", pa.string()),
            pa.field("impression_count", pa.int64()),
        ]
    )


def _str_or_none(value) -> str | None:
    return str(value) if value is not None else None


def convert_newsletter_summaries_to_records(summaries: list[dict]) -> list[dict]:
    return [
        {
            "newsletter_id": str(row["newsletter_id"]),
            "account_id": str(row["account_id"]),
            "created_at": row["created_at"],
            "treatment_id": _str_or_none(row.get("treatment_id")),
            "experience_id": _str_or_none(row.get("experience_id")),
            "recommender_name": row.get("recommender_name"),
            "recommender_version": row.get("recommender_version"),
            "newsletter_feedback": row.get("feedback"),
            "impression_count": int(row.get("impression_count") or 0),
        }
        for row in summaries
    ]


def impression_schema():
    """Fixed parquet schema for impression rows."""
    import pyarrow as pa

    return pa.schema(
        [
            pa.field("impression_id", pa.string()),
            pa.field("newsletter_id", pa.string()),
            pa.field("account_id", pa.string()),
            pa.field("newsletter_created_at", pa.timestamp("us")),
            pa.field("article_id", pa.string()),
            pa.field("position", pa.int64()),
            pa.field("position_in_section", pa.int64()),
            pa.field("section_position", pa.int64()),
            pa.field("section_title", pa.string()),
            pa.field("section_flavor", pa.string()),
            pa.field("section_personalized", pa.bool_()),
            pa.field("section_seed_entity_id", pa.string()),
            pa.field("impression_feedback", pa.bool_()),
        ]
    )


def convert_impressions_to_records(rows: list[dict]) -> list[dict]:
    return [
        {
            "impression_id": str(row["impression_id"]),
            "newsletter_id": str(row["newsletter_id"]),
            "account_id": str(row["account_id"]),
            "newsletter_created_at": row["newsletter_created_at"],
            "article_id": str(row["article_id"]),
            "position": row.get("position"),
            "position_in_section": row.get("position_in_section"),
            "section_position": row.get("section_position"),
            "section_title": row.get("section_title"),
            "section_flavor": row.get("section_flavor"),
            "section_personalized": row.get("section_personalized"),
            "section_seed_entity_id": _str_or_none(row.get("section_seed_entity_id")),
            "impression_feedback": row.get("feedback"),
        }
        for row in rows
    ]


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
