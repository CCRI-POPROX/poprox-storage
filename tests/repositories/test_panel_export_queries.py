from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import text

from poprox_concepts.domain import Article, ImpressedSection, Impression, Newsletter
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
