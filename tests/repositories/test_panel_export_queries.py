from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import text

from poprox_concepts.domain import Article, ImpressedSection, Impression, Newsletter
from poprox_storage.repositories.account_interest_log import DbAccountInterestRepository
from poprox_storage.repositories.accounts import DbAccountRepository
from poprox_storage.repositories.articles import DbArticleRepository
from poprox_storage.repositories.experiments import DbExperimentRepository
from poprox_storage.repositories.newsletters import DbNewsletterRepository
from poprox_storage.repositories.qualtrics_survey import DbQualtricsSurveyRepository
from tests import clear_tables

START = datetime(2025, 1, 1)
END = datetime(2025, 3, 1)


def _clear(conn):
    clear_tables(
        conn,
        "impressions",
        "clicks",
        "impressed_sections",
        "section_types",
        "newsletters",
        "article_placements",
        "articles",
    )


def _store_articles(conn, n):
    article_repo = DbArticleRepository(conn)
    ids = [
        article_repo.store_article(
            Article(headline=f"headline-{i}", url=f"url-{i}", external_id=f"ext-{uuid4()}", source="tests")
        )
        for i in range(n)
    ]
    return article_repo.fetch_articles_by_id(ids)


def _store_newsletter(conn, account_id, created_at, sections):
    newsletter_repo = DbNewsletterRepository(conn)
    newsletter_id = uuid4()
    newsletter = Newsletter(
        newsletter_id=newsletter_id,
        account_id=account_id,
        sections=[
            ImpressedSection(
                title=title,
                flavor="topic" if title else None,
                personalized=personalized,
                impressions=[
                    Impression(newsletter_id=newsletter_id, position=pos, article=article)
                    for pos, article in enumerate(articles, start=1)
                ],
            )
            for title, personalized, articles in sections
        ],
        subject="subject",
        body_html="html",
    )
    newsletter_repo.store_newsletter(newsletter)
    conn.execute(
        text("update newsletters set created_at = :created_at where newsletter_id = :newsletter_id"),
        {"created_at": created_at, "newsletter_id": newsletter_id},
    )
    return newsletter


def test_newsletter_summaries_and_impressions(db_engine):
    with db_engine.connect() as conn:
        _clear(conn)
        account_repo = DbAccountRepository(conn)
        newsletter_repo = DbNewsletterRepository(conn)

        acct_1 = account_repo.store_new_account(email=f"{uuid4()}@example.com", source="test")
        acct_2 = account_repo.store_new_account(email=f"{uuid4()}@example.com", source="test")
        articles = _store_articles(conn, 4)

        # Two sections with 3 impressions in total, inside the window
        nl_1 = _store_newsletter(
            conn,
            acct_1.account_id,
            START + timedelta(days=1),
            [("Your Top Stories", True, articles[:2]), ("In Other News", False, articles[2:3])],
        )
        # One impression, outside the window
        _store_newsletter(conn, acct_1.account_id, END + timedelta(days=1), [(None, True, articles[:1])])
        # Another account inside the window
        nl_3 = _store_newsletter(conn, acct_2.account_id, START + timedelta(days=2), [(None, True, articles[3:4])])

        newsletter_repo.store_newsletter_feedback(acct_1.account_id, nl_1.newsletter_id, "positive")
        first_impression = nl_1.sections[0].impressions[0]
        newsletter_repo.store_impression_feedback(first_impression.impression_id, False)

        summaries = newsletter_repo.fetch_newsletter_summaries_between(
            START, END, [acct_1.account_id, acct_2.account_id], batch_size=1
        )
        by_id = {row["newsletter_id"]: row for row in summaries}
        assert set(by_id) == {nl_1.newsletter_id, nl_3.newsletter_id}
        assert by_id[nl_1.newsletter_id]["impression_count"] == 3
        assert by_id[nl_1.newsletter_id]["feedback"] == "positive"
        assert by_id[nl_3.newsletter_id]["impression_count"] == 1
        assert by_id[nl_3.newsletter_id]["account_id"] == acct_2.account_id

        # No account filter means every account; an empty list means nobody
        assert len(newsletter_repo.fetch_newsletter_summaries_between(START, END, None)) == 2
        assert newsletter_repo.fetch_newsletter_summaries_between(START, END, []) == []

        batches = list(
            newsletter_repo.iter_impressions_between(START, END, [acct_1.account_id, acct_2.account_id], batch_size=1)
        )
        assert len(batches) == 2
        rows = [row for batch in batches for row in batch]
        assert len(rows) == 4

        nl_1_rows = sorted((r for r in rows if r["newsletter_id"] == nl_1.newsletter_id), key=lambda r: r["position"])
        assert [r["position"] for r in nl_1_rows] == [1, 2, 3]
        assert [r["section_title"] for r in nl_1_rows] == ["Your Top Stories", "Your Top Stories", "In Other News"]
        assert [r["section_personalized"] for r in nl_1_rows] == [True, True, False]
        assert [r["section_position"] for r in nl_1_rows] == [1, 1, 2]
        assert [r["position_in_section"] for r in nl_1_rows] == [1, 2, 1]
        assert nl_1_rows[0]["feedback"] is False
        assert nl_1_rows[1]["feedback"] is None
        assert all(r["account_id"] == acct_1.account_id for r in nl_1_rows)

        assert list(newsletter_repo.iter_impressions_between(START, END, [])) == []


def test_fetch_newsletter_dates_between_without_account_filter(db_engine):
    with db_engine.connect() as conn:
        _clear(conn)
        account_repo = DbAccountRepository(conn)
        acct = account_repo.store_new_account(email=f"{uuid4()}@example.com", source="test")
        articles = _store_articles(conn, 1)
        _store_newsletter(conn, acct.account_id, START + timedelta(days=1), [(None, True, articles)])

        rows = DbNewsletterRepository(conn).fetch_newsletter_dates_between(START, END)
        assert rows is not None
        assert len(rows) == 1


def test_empty_account_lists_return_nothing(db_engine):
    """An empty account list must not silently turn into "every account"."""
    with db_engine.connect() as conn:
        _clear(conn)
        account_repo = DbAccountRepository(conn)
        acct = account_repo.store_new_account(email=f"{uuid4()}@example.com", source="test")
        articles = _store_articles(conn, 1)
        _store_newsletter(conn, acct.account_id, START + timedelta(days=1), [(None, True, articles)])

        assert DbNewsletterRepository(conn).fetch_newsletters_between(START, END, []) == []
        assert len(DbNewsletterRepository(conn).fetch_newsletters_between(START, END, None)) == 1
        assert account_repo.fetch_logins_between(START, END, []) == []
        assert DbExperimentRepository(conn).fetch_assignments_between(START, END, []) == []
        assert DbQualtricsSurveyRepository(conn).fetch_clean_responses_between(START, END, []) == []
        assert DbQualtricsSurveyRepository(conn).fetch_survey_instances_sent_between(START, END, []) == []


def test_batched_interest_queries_match_per_account_queries(db_engine):
    with db_engine.connect() as conn:
        account_repo = DbAccountRepository(conn)
        interest_repo = DbAccountInterestRepository(conn)

        topic_id = conn.execute(
            text(
                "insert into entities (entity_type, name, source) values ('topic', :name, 'tests') returning entity_id"
            ),
            {"name": f"Topic {uuid4()}"},
        ).scalar_one()
        person_id = conn.execute(
            text(
                "insert into entities (entity_type, name, source) values ('person', :name, 'tests') returning entity_id"
            ),
            {"name": f"Person {uuid4()}"},
        ).scalar_one()

        acct_1 = account_repo.store_new_account(email=f"{uuid4()}@example.com", source="test")
        acct_2 = account_repo.store_new_account(email=f"{uuid4()}@example.com", source="test")

        log = text(
            "insert into account_interest_log (account_id, entity_id, preference, created_at) "
            "values (:account_id, :entity_id, :preference, :created_at)"
        )
        # acct_1 rates the topic twice (a revision) and a person once; acct_2 rates the topic once
        conn.execute(
            log, {"account_id": acct_1.account_id, "entity_id": topic_id, "preference": 2, "created_at": START}
        )
        conn.execute(
            log,
            {
                "account_id": acct_1.account_id,
                "entity_id": topic_id,
                "preference": 5,
                "created_at": START + timedelta(days=10),
            },
        )
        conn.execute(
            log, {"account_id": acct_1.account_id, "entity_id": person_id, "preference": 4, "created_at": START}
        )
        conn.execute(
            log, {"account_id": acct_2.account_id, "entity_id": topic_id, "preference": 3, "created_at": START}
        )

        ids = [acct_1.account_id, acct_2.account_id]

        current_topics = interest_repo.fetch_topic_preferences_for_accounts(ids, batch_size=1)
        assert sorted((i.account_id, i.preference) for i in current_topics) == sorted(
            [(acct_1.account_id, 5), (acct_2.account_id, 3)]
        )

        history = interest_repo.fetch_topic_preference_history_for_accounts(ids, batch_size=1)
        acct_1_history = [i for i in history if i.account_id == acct_1.account_id]
        assert len(acct_1_history) == 3
        assert [i.preference for i in acct_1_history if i.entity_id == topic_id] == [2, 5]

        # Same results as the existing one-account-at-a-time methods
        per_account_history = interest_repo.fetch_topic_preference_history(
            acct_1.account_id
        ) + interest_repo.fetch_topic_preference_history(acct_2.account_id)
        assert sorted((i.account_id, i.entity_id, i.preference) for i in history) == sorted(
            (i.account_id, i.entity_id, i.preference) for i in per_account_history
        )

        all_current = interest_repo.fetch_account_interests_for_accounts([acct_1.account_id])
        assert {i.entity_type for i in all_current} == {"topic", "person"}

        assert interest_repo.fetch_topic_preferences_for_accounts([]) == []

        conn.execute(
            text("delete from account_interest_log where account_id = any(:ids)"),
            {"ids": ids},
        )
        conn.execute(text("delete from entities where entity_id = any(:ids)"), {"ids": [topic_id, person_id]})
        conn.commit()
