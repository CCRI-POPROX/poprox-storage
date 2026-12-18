import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import Connection, case, func, select

from poprox_concepts.domain import AccountInterest
from poprox_storage.repositories.data_stores.db import DEFAULT_ACCOUNT_BATCH_SIZE, DatabaseRepository, _batched
from poprox_storage.repositories.data_stores.s3 import S3Repository

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


class DbAccountInterestRepository(DatabaseRepository):
    def __init__(self, connection: Connection):
        super().__init__(connection)
        self.tables = self._load_tables("account_interest_log", "entities", "account_current_interest_view")

    def store_topic_preference(
        self,
        account_id: UUID,
        entity_id: UUID,
        preference: int,
        frequency: int,
    ) -> UUID | None:
        interest_log_tbl = self.tables["account_interest_log"]
        return self._upsert_and_return_id(
            self.conn,
            interest_log_tbl,
            {
                "account_id": account_id,
                "entity_id": entity_id,
                "preference": preference,
                "frequency": frequency,
            },
        )

    def store_topic_preferences(self, account_id: UUID, interests: list[AccountInterest]) -> int:
        failed = 0

        for interest in interests:
            try:
                log_id = self.store_topic_preference(
                    account_id,
                    interest.entity_id,
                    interest.preference,
                    interest.frequency,
                )
                if log_id is None:
                    msg = f"Account Interest insert failed for account interest {interest}"
                    raise RuntimeError(msg)
            except RuntimeError as exc:
                logger.error(exc)
                failed += 1
        return failed

    def fetch_entity_by_name(self, entity_name: str, exclude_types: list[str] | None = None) -> UUID | None:
        entity_tbl = self.tables["entities"]

        exclude_types = exclude_types or []

        # Names don't identify entities uniquely, so return a deterministic match
        query = (
            select(entity_tbl.c.entity_id)
            .where(entity_tbl.c.entity_type.notin_(exclude_types))
            .filter(func.lower(entity_tbl.c.name) == func.lower(entity_name))
            .order_by(entity_tbl.c.entity_id.asc())
            .limit(1)
        )
        result = self.conn.execute(query).first()

        if result is not None:
            result = result.entity_id
        return result

    def fetch_entities_by_partial_name(
        self, partial_name: str, limit: int = 20, page: int = 1, exclude_types: list[str] | None = None
    ) -> dict:
        entity_tbl = self.tables["entities"]

        # Calculate offset
        offset = (page - 1) * limit

        # Build where conditions
        where_conditions = [func.lower(entity_tbl.c.name).like(f"%{partial_name.lower()}%")]
        if exclude_types:
            where_conditions.append(entity_tbl.c.entity_type.notin_(exclude_types))

        # Query with ordering by relevance: exact match first, then starts with, then contains
        query = (
            select(
                entity_tbl.c.name,
                entity_tbl.c.entity_type,
            )
            .where(*where_conditions)
            .order_by(
                # Exact match gets highest priority (1)
                case((func.lower(entity_tbl.c.name) == partial_name.lower(), 1), else_=2).asc(),
                # Then starts with (2), else contains (3)
                case((func.lower(entity_tbl.c.name).like(f"{partial_name.lower()}%"), 2), else_=3).asc(),
                # Finally alphabetical
                entity_tbl.c.name.asc(),
            )
            .limit(limit)
            .offset(offset)
        )

        results = self.conn.execute(query).all()

        # Get total count for pagination
        count_subquery = select(entity_tbl.c.entity_id).where(*where_conditions).subquery()
        total_count = self.conn.execute(select(func.count()).select_from(count_subquery)).scalar()

        entities = []
        for row in results:
            entities.append(
                {
                    "name": row.name,
                    "entity_type": getattr(row, "entity_type", "entity"),
                }
            )

        return {
            "entities": entities,
            "total_count": total_count,
            "page": page,
            "per_page": limit,
            "total_pages": (total_count + limit - 1) // limit,
        }

    def fetch_topic_preferences(self, account_id: UUID) -> list[AccountInterest]:
        current_interest_tbl = self.tables["account_current_interest_view"]
        entity_tbl = self.tables["entities"]
        query = (
            select(
                current_interest_tbl.c.entity_id,
                current_interest_tbl.c.preference,
                current_interest_tbl.c.frequency,
                current_interest_tbl.c.created_at,
                entity_tbl.c.name,
                entity_tbl.c.entity_type,
            )
            .join(entity_tbl, current_interest_tbl.c.entity_id == entity_tbl.c.entity_id)
            .where(
                current_interest_tbl.c.account_id == account_id,
                entity_tbl.c.entity_type.in_(["topic"]),
            )
        )
        results = self.conn.execute(query).all()
        results = [
            AccountInterest(
                account_id=account_id,
                entity_name=row.name,
                entity_id=row.entity_id,
                entity_type=row.entity_type,
                preference=row.preference,
                frequency=row.frequency,
                created_at=row.created_at,
            )
            for row in results
        ]
        return results

    def fetch_entity_preferences(self, account_id: UUID, exclude_types: list[str] | None = None) -> list[dict]:
        """Fetch entity preferences for an account as list of dicts with entity_name, preference, entity_type.

        Args:
            account_id: UUID of the account
            exclude_types: Optional list of entity types to exclude (e.g., ["topic"])
        """
        current_interest_tbl = self.tables["account_current_interest_view"]
        entity_tbl = self.tables["entities"]

        # Build where conditions
        where_conditions = [current_interest_tbl.c.account_id == account_id]
        if exclude_types:
            where_conditions.append(entity_tbl.c.entity_type.notin_(exclude_types))

        query = (
            select(
                current_interest_tbl.c.entity_id,
                current_interest_tbl.c.preference,
                current_interest_tbl.c.frequency,
                entity_tbl.c.name,
                entity_tbl.c.entity_type,
            )
            .join(entity_tbl, current_interest_tbl.c.entity_id == entity_tbl.c.entity_id)
            .where(*where_conditions)
        )
        results = self.conn.execute(query).all()
        preferences = [
            {
                "entity_id": row.entity_id,
                "entity_name": row.name,
                "entity_type": row.entity_type,
                "preference": row.preference,
                "frequency": row.frequency,
            }
            for row in results
        ]
        return preferences

    def fetch_account_interests(self, account_id: UUID) -> list[AccountInterest]:
        """Fetch all account interests"""
        current_interest_tbl = self.tables["account_current_interest_view"]
        entity_tbl = self.tables["entities"]
        query = (
            select(
                current_interest_tbl.c.entity_id,
                current_interest_tbl.c.preference,
                current_interest_tbl.c.frequency,
                current_interest_tbl.c.created_at,
                entity_tbl.c.name,
                entity_tbl.c.entity_type,
            )
            .join(entity_tbl, current_interest_tbl.c.entity_id == entity_tbl.c.entity_id)
            .where(current_interest_tbl.c.account_id == account_id)
        )
        results = self.conn.execute(query).all()
        interests = [
            AccountInterest(
                account_id=account_id,
                entity_id=row.entity_id,
                entity_name=row.name,
                entity_type=row.entity_type,
                preference=row.preference,
                frequency=row.frequency,
                created_at=row.created_at,
            )
            for row in results
        ]
        return interests

    def fetch_topic_preference_history(self, account_id: UUID) -> list[AccountInterest]:
        interest_log_tbl = self.tables["account_interest_log"]
        entity_tbl = self.tables["entities"]
        query = (
            select(
                interest_log_tbl.c.entity_id,
                interest_log_tbl.c.preference,
                interest_log_tbl.c.frequency,
                interest_log_tbl.c.created_at,
                entity_tbl.c.name,
                entity_tbl.c.entity_type,
            )
            .join(entity_tbl, interest_log_tbl.c.entity_id == entity_tbl.c.entity_id)
            .where(interest_log_tbl.c.account_id == account_id)
            .order_by(interest_log_tbl.c.created_at.asc())
        )

        results = self.conn.execute(query).all()
        interests_logs = [
            AccountInterest(
                account_id=account_id,
                entity_id=row.entity_id,
                entity_name=row.name,
                entity_type=row.entity_type,
                preference=row.preference,
                frequency=row.frequency,
                created_at=row.created_at,
            )
            for row in results
        ]
        return interests_logs

    def fetch_topic_preferences_for_accounts(
        self, account_ids: list[UUID], batch_size: int = DEFAULT_ACCOUNT_BATCH_SIZE
    ) -> list[AccountInterest]:
        """Current topic preferences for many accounts, in a few batched queries instead of one per account."""
        return self._fetch_interests_for_accounts(
            self.tables["account_current_interest_view"], account_ids, batch_size, entity_types=["topic"]
        )

    def fetch_account_interests_for_accounts(
        self, account_ids: list[UUID], batch_size: int = DEFAULT_ACCOUNT_BATCH_SIZE
    ) -> list[AccountInterest]:
        """Current interests of every entity type for many accounts, in batched queries."""
        return self._fetch_interests_for_accounts(
            self.tables["account_current_interest_view"], account_ids, batch_size, entity_types=None
        )

    def fetch_topic_preference_history_for_accounts(
        self, account_ids: list[UUID], batch_size: int = DEFAULT_ACCOUNT_BATCH_SIZE
    ) -> list[AccountInterest]:
        """
        Full interest-log history (every stored preference write, oldest first) for many accounts.

        Matches `fetch_topic_preference_history()`, which returns log rows of all entity types.
        """
        return self._fetch_interests_for_accounts(
            self.tables["account_interest_log"], account_ids, batch_size, entity_types=None
        )

    def _fetch_interests_for_accounts(
        self,
        interest_tbl,
        account_ids: list[UUID],
        batch_size: int,
        entity_types: list[str] | None,
    ) -> list[AccountInterest]:
        entity_tbl = self.tables["entities"]

        base_query = select(
            interest_tbl.c.account_id,
            interest_tbl.c.entity_id,
            interest_tbl.c.preference,
            interest_tbl.c.frequency,
            interest_tbl.c.created_at,
            entity_tbl.c.name,
            entity_tbl.c.entity_type,
        ).join(entity_tbl, interest_tbl.c.entity_id == entity_tbl.c.entity_id)
        if entity_types is not None:
            base_query = base_query.where(entity_tbl.c.entity_type.in_(entity_types))

        interests = []
        for batch in _batched(account_ids, batch_size):
            if batch is None:
                continue
            query = base_query.where(interest_tbl.c.account_id.in_(batch)).order_by(
                interest_tbl.c.account_id, interest_tbl.c.created_at.asc()
            )
            interests.extend(
                AccountInterest(
                    account_id=row.account_id,
                    entity_id=row.entity_id,
                    entity_name=row.name,
                    entity_type=row.entity_type,
                    preference=row.preference,
                    frequency=row.frequency,
                    created_at=row.created_at,
                )
                for row in self.conn.execute(query)
            )
        return interests


class S3AccountInterestRepository(S3Repository):
    def store_as_parquet(
        self,
        interests: list[AccountInterest],
        bucket_name: str,
        file_prefix: str,
        start_time: datetime = None,
    ):
        records = convert_to_records(interests)
        return self._write_records_as_parquet(records, bucket_name, file_prefix, start_time)


def convert_to_records(interests: list[AccountInterest]) -> list[dict]:
    records = []
    for interest in interests:
        records.append(
            {
                "account_id": str(interest.account_id),
                "entity_id": str(interest.entity_id),
                "entity_name": interest.entity_name,
                "entity_type": interest.entity_type,
                "preference": interest.preference,
                "frequency": interest.frequency,
                "created_at": interest.created_at,
            }
        )

    return records
