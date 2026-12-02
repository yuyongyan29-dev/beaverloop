"""Replay the archive contract against a migrated and restored local database."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

REVISION = "27b7303baf41bb28babc610ac8eaa486e1ddfab5"
LEGACY = ("bookmarks", "0045_userprofile_hide_bundles_bookmarkbundle")
NOW = datetime(2025, 8, 21, tzinfo=UTC)
ORIGINAL_URL = "https://EXAMPLE.invalid/saved/?z=2&a=1"
PRESERVED = ("id", "owner_id", "title", "url", "is_archived", "date_added", "date_modified")


def copy_database(source, destination):
    with (
        closing(sqlite3.connect(source)) as original,
        closing(sqlite3.connect(destination)) as copy,
    ):
        original.backup(copy)


def seed_legacy(connection):
    from django.db.migrations.executor import MigrationExecutor

    migration = MigrationExecutor(connection)
    targets = [node for node in migration.loader.graph.leaf_nodes() if node[0] != LEGACY[0]]
    targets.append(LEGACY)
    migration.migrate(targets)
    apps = migration.loader.project_state(targets).apps
    user = apps.get_model("auth", "User").objects.create(username="beaverloop-owner")
    apps.get_model("bookmarks", "UserProfile").objects.create(user_id=user.pk)
    bookmark = apps.get_model("bookmarks", "Bookmark")
    tag = apps.get_model("bookmarks", "Tag").objects.create(
        owner_id=user.pk, name="legacy-tag", date_added=NOW
    )
    for archived in (False, True):
        record = bookmark.objects.create(
            owner_id=user.pk,
            title=f"Legacy {archived}",
            url=ORIGINAL_URL,
            is_archived=archived,
            date_added=NOW,
            date_modified=NOW,
        )
        record.tags.add(tag)

    return list(bookmark.objects.order_by("id").values_list(*PRESERVED))


def verify_upgrade(connection, before, stable, bulk_stable, overlap_stable):
    from bookmarks.models import ApiToken, Bookmark
    from django.contrib.auth import get_user_model
    from django.db.migrations.executor import MigrationExecutor
    from django.test import Client

    migration = MigrationExecutor(connection)
    migration.migrate(migration.loader.graph.leaf_nodes())
    records = Bookmark.objects.order_by("id")
    assert list(records.values_list(*PRESERVED)) == before
    assert list(records.values_list("url_normalized", flat=True)) == [
        "https://example.invalid/saved?a=1&z=2"
    ] * len(before)
    assert [record.tag_names for record in records] == [["legacy-tag"], ["legacy-tag"]]

    bookmark = records.first()
    other = records.last()
    owner = get_user_model().objects.get(pk=bookmark.owner_id)
    token = ApiToken.objects.create(user=owner, name="Isolated replay")
    client = Client(HTTP_AUTHORIZATION=f"Token {token.key}", HTTP_HOST="localhost")

    def incremental_ids(state, since):
        endpoint = "/api/bookmarks/archived/" if state else "/api/bookmarks/"
        response = client.get(endpoint, {"modified_since": since.isoformat()})
        assert response.status_code == 200
        return {item["id"] for item in response.json()["results"]}

    verify_single_actions(client, bookmark, incremental_ids, stable)
    other.refresh_from_db()
    assert other.is_archived and other.date_modified == NOW
    verify_bulk_actions(connection, client, owner, bookmark, other, incremental_ids, bulk_stable)
    result = {
        "bookmarks": len(before),
        "retry_preserves_timestamp": stable,
        "bulk_no_op": bulk_stable,
    }
    if overlap_stable is not None:
        result["overlapping_requests"] = verify_overlapping_actions(
            connection, client, owner, bookmark, incremental_ids, overlap_stable
        )
    return result


def verify_single_actions(client, bookmark, incremental_ids, stable):
    for action, state in (("archive", True), ("unarchive", False)):
        endpoint = f"/api/bookmarks/{bookmark.pk}/{action}/"
        previous = bookmark.date_modified
        assert client.post(endpoint).status_code == 204
        bookmark.refresh_from_db()
        assert bookmark.is_archived == state and bookmark.date_modified > previous
        first = bookmark.date_modified
        assert bookmark.pk not in incremental_ids(state, first)
        assert client.post(endpoint).status_code == 204
        bookmark.refresh_from_db()
        assert bookmark.is_archived == state
        assert (bookmark.date_modified == first) == stable
        assert (bookmark.pk in incremental_ids(state, first)) == (not stable)


def verify_bulk_actions(connection, client, owner, bookmark, other, incremental_ids, stable):
    from bookmarks.models import Bookmark
    from django.contrib.auth import get_user_model
    from django.test import Client

    browser = Client(HTTP_HOST="localhost")
    browser.force_login(owner)
    foreign_owner = get_user_model().objects.create_user("other-owner")
    foreign = Bookmark.objects.create(
        owner=foreign_owner,
        url="https://example.invalid/other",
        date_modified=NOW,
        date_added=NOW,
    )
    for action, archived, route in (("archive", True, "index"), ("unarchive", False, "archived")):
        Bookmark.objects.filter(pk=foreign.pk).update(is_archived=not archived)
        target = other if archived else bookmark
        changing = bookmark if archived else other
        if not archived:
            assert client.post(f"/api/bookmarks/{target.pk}/unarchive/").status_code == 204
        target.refresh_from_db()
        changing.refresh_from_db()
        original_date = target.date_modified
        previous = changing.date_modified
        run_bulk_action(connection, browser, route, action, [target.pk, changing.pk, foreign.pk])
        target.refresh_from_db()
        changing.refresh_from_db()
        assert changing.is_archived == archived and changing.date_modified > previous
        assert (target.date_modified == original_date) == stable, (
            f"Bulk {action}: existing target date {original_date} became {target.date_modified}"
        )
        assert (target.pk in incremental_ids(archived, original_date)) == (not stable)
        foreign.refresh_from_db()
        assert foreign.is_archived != archived and foreign.date_modified == NOW


def run_bulk_action(connection, browser, route, action, bookmark_ids):
    from django.test.utils import CaptureQueriesContext
    from django.urls import reverse

    with CaptureQueriesContext(connection) as captured:
        response = browser.post(
            reverse(f"linkding:bookmarks.{route}.action"),
            {"bulk_execute": "1", "bulk_action": f"bulk_{action}", "bookmark_id": bookmark_ids},
        )
    assert response.status_code == 302
    updates = [
        query
        for query in captured
        if query["sql"].lstrip().upper().startswith('UPDATE "BOOKMARKS_BOOKMARK"')
    ]
    assert len(updates) == 1, "Batch update must retain one SQL update"


def finish_api_request(client, endpoint):
    from django.db import connections

    try:
        return client.post(endpoint).status_code
    finally:
        connections.close_all()


def overlap_bulk_and_api(connection, browser, client, bookmark, action, route, target):
    from bookmarks.api.routes import BookmarkViewSet
    from django.test import Client

    loaded, resume = Event(), Event()
    get_object = BookmarkViewSet.get_object

    def pause_after_read(view):
        record = get_object(view)
        if view.action == action:
            assert record.pk == bookmark.pk and record.is_archived != target
            loaded.set()
            assert resume.wait(10), "The intervening requests did not finish"
        return record

    detail = f"/api/bookmarks/{bookmark.pk}/"
    delayed_client = Client(**client.defaults)
    with patch.object(BookmarkViewSet, "get_object", pause_after_read), ThreadPoolExecutor(1) as pool:
        delayed = pool.submit(finish_api_request, delayed_client, f"{detail}{action}/")
        try:
            assert loaded.wait(10), "The API did not load the bookmark"
            run_bulk_action(connection, browser, route, action, [bookmark.pk])
            bookmark.refresh_from_db()
            assert bookmark.is_archived == target and bookmark.date_modified > NOW
            bulk_time = bookmark.date_modified
            title = f"Saved while {action} was in flight"
            edit = client.patch(detail, {"title": title}, content_type="application/json")
            assert edit.status_code == 200
            bookmark.refresh_from_db()
            edited = bookmark.date_modified
            assert bookmark.title == title and bookmark.is_archived == target and edited > bulk_time
        finally:
            resume.set()
        assert delayed.result(timeout=10) == 204
    bookmark.refresh_from_db()
    return edited, title


def verify_overlapping_actions(connection, client, owner, bookmark, incremental_ids, stable):
    from bookmarks.models import Bookmark
    from django.test import Client

    browser = Client(HTTP_HOST="localhost")
    browser.force_login(owner)
    outcomes = {}
    expected = {
        "right_state": True,
        "edit_timestamp_preserved": stable,
        "concurrent_edit_preserved": stable,
        "absent_from_incremental": stable,
    }
    for action, target, route in (("archive", True, "index"), ("unarchive", False, "archived")):
        Bookmark.objects.filter(pk=bookmark.pk).update(is_archived=not target, date_modified=NOW)
        edited, title = overlap_bulk_and_api(connection, browser, client, bookmark, action, route, target)
        outcomes[action] = {
            "right_state": bookmark.is_archived == target,
            "edit_timestamp_preserved": bookmark.date_modified == edited,
            "concurrent_edit_preserved": bookmark.title == title,
            "absent_from_incremental": bookmark.pk not in incremental_ids(target, edited),
        }
        assert outcomes[action] == expected, outcomes
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("variant", choices=("baseline", "single", "batch", "overlap"))
    args = parser.parse_args()
    single_stable = args.variant != "baseline"
    bulk_stable = args.variant in {"batch", "overlap"}
    overlap_stable = {"batch": False, "overlap": True}.get(args.variant)
    checkout = args.checkout.resolve()
    revision = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != REVISION:
        parser.error(f"expected Linkding checkout at {REVISION}, got {revision}")

    import django
    from django.conf import settings
    from django.db import connection

    os.chdir(checkout)
    sys.path.insert(0, str(checkout))
    os.environ.update(
        DJANGO_SETTINGS_MODULE="bookmarks.settings.dev",
        LD_DB_ENGINE="sqlite",
        LD_DB_OPTIONS="{}",
        LD_ENABLE_REFRESH_FAVICONS="false",
        LD_ENABLE_SNAPSHOTS="false",
    )
    with TemporaryDirectory(prefix="beaverloop-linkding-") as directory:
        database = Path(directory) / "working.sqlite3"
        backup = Path(directory) / "legacy.sqlite3"
        settings.DATABASES["default"]["NAME"] = database
        settings.HUEY["filename"] = str(Path(directory) / "tasks.sqlite3")
        settings.ALLOWED_HOSTS = ["localhost"]
        django.setup()
        try:
            before = seed_legacy(connection)
            connection.close()
            copy_database(database, backup)
            result = verify_upgrade(connection, before, single_stable, bulk_stable, overlap_stable)
            connection.close()
            copy_database(backup, database)
            assert verify_upgrade(connection, before, single_stable, bulk_stable, overlap_stable) == result
        finally:
            connection.close()
        print(json.dumps({"variant": args.variant, "restored_backup_replayed": True, **result}))


if __name__ == "__main__":
    main()
